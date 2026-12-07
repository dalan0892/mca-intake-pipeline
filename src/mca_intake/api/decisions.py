"""Decisions about inbound emails, and flags for a human.

A decision is recorded once per email: repeating it changes nothing, a different one is a
conflict. Every change of a call happens in one transaction, and every decision writes an event.
The reason text comes from a model or a person and is stored as data, never logged.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Self

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    WithJsonSchema,
    model_validator,
)
from pydantic_core import PydanticCustomError
from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from mca_intake.api.cases import is_open
from mca_intake.api.deps import get_session
from mca_intake.db.models import (
    Case,
    CaseFlag,
    CaseThread,
    Document,
    Event,
    InboundAttachment,
    InboundItemRecord,
)
from mca_intake.domain import (
    CONFIDENCE_THRESHOLD,
    CaseCreatedPayload,
    CaseStatus,
    Classification,
    DecisionKind,
    DecisionPayload,
    EventType,
    FlagDecisionPayload,
    FlagRaisedPayload,
    FlagSeverity,
    Role,
)
from mca_intake.errors import ConflictError, NotFoundError

ITEM_NOT_FOUND = "inbound item not found"
CASE_NOT_FOUND = "case not found"
# A flag decision says what the email is; noise is a decision of its own.
DECISION_CLASSES = (Classification.NEW_APPLICATION, Classification.REPLY)


def _decision_class(value: object) -> object:
    if value not in DECISION_CLASSES:
        expected = " or ".join(repr(c.value) for c in DECISION_CLASSES)
        raise PydanticCustomError(
            "literal_error", "Input should be {expected}", {"expected": expected}
        )
    return value


DecisionClass = Annotated[
    Classification,
    BeforeValidator(_decision_class),
    WithJsonSchema({"type": "string", "enum": [c.value for c in DECISION_CLASSES]}),
]


class DecisionIn(BaseModel):
    """A decision about one email; which fields apply depends on `kind`."""

    model_config = ConfigDict(extra="forbid")

    kind: DecisionKind
    decided_by: Role
    reason: str = Field(default="", max_length=2000)
    confidence: float | None = Field(default=None, ge=0, le=1)
    case_id: uuid.UUID | None = None
    company: str | None = Field(default=None, min_length=1, max_length=255)
    previous_case_id: uuid.UUID | None = None
    classification: DecisionClass | None = None
    flag_kind: str | None = Field(default=None, min_length=1, max_length=50)

    @model_validator(mode="after")
    def _fields_fit_kind(self) -> Self:
        for problem in decision_input_problems(self):
            raise ValueError(problem)
        return self


def decision_input_problems(decision: DecisionIn) -> list[str]:
    """Why the fields of a decision do not fit its kind; empty when they do."""
    problems: list[str] = []
    if decision.kind == DecisionKind.LINK and decision.case_id is None:
        problems.append("link needs case_id")
    if decision.kind == DecisionKind.NEW_CASE:
        if decision.company is None:
            problems.append("new_case needs company")
        if decision.case_id is not None:
            problems.append("new_case takes no case_id")
    if decision.kind == DecisionKind.FLAG and (
        decision.flag_kind is None or decision.classification is None
    ):
        problems.append("flag needs flag_kind and classification")
    if decision.kind != DecisionKind.NEW_CASE and decision.previous_case_id is not None:
        problems.append("previous_case_id is only for new_case")
    if decision.kind != DecisionKind.FLAG and (
        decision.flag_kind is not None or decision.classification is not None
    ):
        problems.append("flag_kind and classification are only for flag")
    if (
        decision.decided_by == Role.AGENT
        and decision.kind in (DecisionKind.LINK, DecisionKind.NEW_CASE)
        and (decision.confidence is None or decision.confidence < CONFIDENCE_THRESHOLD)
    ):
        problems.append(f"an agent's {decision.kind} needs confidence >= {CONFIDENCE_THRESHOLD}")
    return problems


class DecisionOut(BaseModel):
    """The decision as stored."""

    inbound_item_id: uuid.UUID
    kind: DecisionKind
    classification: str
    case_id: uuid.UUID | None
    flag_id: uuid.UUID | None
    duplicate: bool


class FlagIn(BaseModel):
    """A flag for a human about a case, an email, or both."""

    model_config = ConfigDict(extra="forbid")

    case_id: uuid.UUID | None = None
    inbound_item_id: uuid.UUID | None = None
    kind: str = Field(min_length=1, max_length=50)
    severity: FlagSeverity
    created_by: Role
    reason: str = Field(default="", max_length=2000)

    @model_validator(mode="after")
    def _has_subject(self) -> Self:
        if self.case_id is None and self.inbound_item_id is None:
            raise ValueError("a flag needs case_id or inbound_item_id")
        return self


class FlagOut(BaseModel):
    """A stored flag."""

    id: uuid.UUID
    case_id: uuid.UUID | None
    inbound_item_id: uuid.UUID | None
    kind: str
    severity: str
    created_by: str
    reason: str
    created_at: datetime
    duplicate: bool


@dataclass(frozen=True, slots=True)
class StoredDecision:
    """The decision recorded for an email: its kind and the case it named."""

    kind: str
    case_id: uuid.UUID | None


def is_same_decision(request: DecisionIn, stored: StoredDecision) -> bool:
    """Whether the request repeats the stored decision: same kind, and same case unless new."""
    if request.kind != stored.kind:
        return False
    return request.kind == DecisionKind.NEW_CASE or request.case_id == stored.case_id


def _decision_fields(item_id: uuid.UUID, decision: DecisionIn) -> DecisionPayload:
    return DecisionPayload(
        inbound_item_id=item_id,
        decision=decision.kind,
        decided_by=decision.decided_by,
        confidence=decision.confidence,
        reason=decision.reason,
    )


def _event(case_id: uuid.UUID | None, event_type: EventType, payload: BaseModel) -> Event:
    return Event(case_id=case_id, type=event_type.value, payload=payload.model_dump(mode="json"))


def _require_case(session: Session, case_id: uuid.UUID | None) -> Case | None:
    if case_id is None:
        return None
    case = session.get(Case, case_id, with_for_update=True)
    if case is None:
        raise NotFoundError(CASE_NOT_FOUND)
    return case


def _add_thread(session: Session, case_id: uuid.UUID, item: InboundItemRecord) -> None:
    if item.thread_key is None:
        return
    session.execute(
        insert(CaseThread)
        .values(id=uuid.uuid4(), case_id=case_id, source=item.source, thread_key=item.thread_key)
        .on_conflict_do_nothing(index_elements=["case_id", "source", "thread_key"])
    )


def _add_documents(session: Session, case_id: uuid.UUID, item: InboundItemRecord) -> None:
    attachments = session.scalars(
        select(InboundAttachment)
        .where(InboundAttachment.inbound_item_id == item.id)
        .order_by(InboundAttachment.position)
    )
    for attachment in attachments:
        session.execute(
            insert(Document)
            .values(
                id=uuid.uuid4(),
                case_id=case_id,
                inbound_item_id=item.id,
                filename=attachment.filename,
                content_type=attachment.content_type,
                sha256=attachment.sha256,
            )
            .on_conflict_do_nothing(index_elements=["case_id", "sha256"])
        )


def raise_flag(session: Session, flag_in: FlagIn) -> tuple[CaseFlag, bool]:
    """The open flag with this case, email and kind, and whether this call created it."""
    case_id, item_id, kind = flag_in.case_id, flag_in.inbound_item_id, flag_in.kind
    inserted = session.execute(
        insert(CaseFlag)
        .values(id=uuid.uuid4(), **flag_in.model_dump())
        .on_conflict_do_nothing(
            index_elements=["case_id", "inbound_item_id", "kind"],
            index_where=text("resolved_at IS NULL"),
        )
        .returning(CaseFlag.id)
    ).scalar_one_or_none()
    open_flag = session.scalars(
        select(CaseFlag).where(
            CaseFlag.case_id.is_not_distinct_from(case_id),
            CaseFlag.inbound_item_id.is_not_distinct_from(item_id),
            CaseFlag.kind == kind,
            CaseFlag.resolved_at.is_(None),
        )
    ).one()
    return open_flag, inserted is not None


def _flag_event(flag: CaseFlag) -> Event:
    payload = FlagRaisedPayload(
        flag_id=flag.id,
        inbound_item_id=flag.inbound_item_id,
        kind=flag.kind,
        severity=FlagSeverity(flag.severity),
        created_by=Role(flag.created_by),
    )
    return _event(flag.case_id, EventType.FLAG_RAISED, payload)


def _repeat(item: InboundItemRecord, decision: DecisionIn) -> DecisionOut:
    return DecisionOut(
        inbound_item_id=item.id,
        kind=decision.kind,
        classification=item.classification or "",
        case_id=item.case_id,
        flag_id=item.decision_flag_id,
        duplicate=True,
    )


def _link(session: Session, item: InboundItemRecord, case: Case, decision: DecisionIn) -> None:
    item.case_id = case.id
    item.classification = Classification.REPLY
    _add_thread(session, case.id, item)
    _add_documents(session, case.id, item)
    if case.status == CaseStatus.AWAITING_CLIENT:
        case.status = CaseStatus.IN_PROGRESS
    session.add(_event(case.id, EventType.CASE_LINKED, _decision_fields(item.id, decision)))


def _new_case(session: Session, item: InboundItemRecord, decision: DecisionIn) -> uuid.UUID:
    case = Case(
        id=uuid.uuid4(),
        status=CaseStatus.IN_PROGRESS,
        source=item.source,
        sender=item.sender,
        thread_key=item.thread_key,
        company_name=decision.company,
    )
    session.add(case)
    session.flush()
    _add_thread(session, case.id, item)
    _add_documents(session, case.id, item)
    item.case_id = case.id
    item.classification = Classification.NEW_APPLICATION
    payload = CaseCreatedPayload(
        **_decision_fields(item.id, decision).model_dump(),
        previous_case_id=decision.previous_case_id,
    )
    session.add(_event(case.id, EventType.CASE_CREATED, payload))
    return case.id


def _flag(session: Session, item: InboundItemRecord, decision: DecisionIn) -> uuid.UUID:
    item.classification = decision.classification
    flag_in = FlagIn(
        case_id=decision.case_id,
        inbound_item_id=item.id,
        kind=decision.flag_kind or "",
        severity=FlagSeverity.HARD,
        created_by=decision.decided_by,
        reason=decision.reason,
    )
    flag, created = raise_flag(session, flag_in)
    severity_before = None if created else FlagSeverity(flag.severity)
    # A flag decision blocks the case: an open soft flag of the same kind becomes hard.
    # The decision is recorded once, so its event is written whether the flag is new or not.
    flag.severity = FlagSeverity.HARD
    payload = FlagDecisionPayload(
        **_decision_fields(item.id, decision).model_dump(),
        flag_id=flag.id,
        kind=flag.kind,
        severity_before=severity_before,
    )
    session.add(_event(flag.case_id, EventType.FLAG_RAISED, payload))
    return flag.id


def record_decision(session: Session, item_id: uuid.UUID, decision: DecisionIn) -> DecisionOut:
    """Apply a decision to an email once; the caller commits.

    Raises:
        NotFoundError: the email or a case it names does not exist.
        ConflictError: the email has another decision, or a link targets a closed case.
    """
    item = session.get(InboundItemRecord, item_id, with_for_update=True)
    if item is None:
        raise NotFoundError(ITEM_NOT_FOUND)
    case = _require_case(session, decision.case_id)
    _require_case(session, decision.previous_case_id)
    if item.decision is not None:
        if is_same_decision(decision, StoredDecision(item.decision, item.decision_case_id)):
            return _repeat(item, decision)
        raise ConflictError("inbound item already has another decision")
    flag_id = None
    if decision.kind == DecisionKind.LINK:
        if case is None:
            raise NotFoundError(CASE_NOT_FOUND)
        if not is_open(case.status):
            raise ConflictError("case is closed")
        _link(session, item, case, decision)
    elif decision.kind == DecisionKind.NEW_CASE:
        _new_case(session, item, decision)
    elif decision.kind == DecisionKind.NOISE:
        item.classification = Classification.NOISE
        item.case_id = decision.case_id
        payload = _decision_fields(item.id, decision)
        session.add(_event(decision.case_id, EventType.NOISE_RECEIVED, payload))
    else:
        flag_id = _flag(session, item, decision)
    item.decision = decision.kind
    item.decision_case_id = (
        item.case_id if decision.kind == DecisionKind.NEW_CASE else decision.case_id
    )
    item.decision_flag_id = flag_id
    session.flush()
    return DecisionOut(
        inbound_item_id=item.id,
        kind=decision.kind,
        classification=item.classification or "",
        case_id=item.case_id,
        flag_id=flag_id,
        duplicate=False,
    )


def create_flag(session: Session, flag_in: FlagIn) -> FlagOut:
    """Raise a flag unless the same one is open; the caller commits.

    Raises:
        NotFoundError: the case or the email it names does not exist.
    """
    # Lock in the decision path's order (email, then case) before the insert, so a
    # concurrent flag decision on the same email cannot deadlock with this call.
    # KEY SHARE is the lock the foreign-key check would take anyway.
    key_share = {"read": True, "key_share": True}
    if (
        flag_in.inbound_item_id is not None
        and session.get(InboundItemRecord, flag_in.inbound_item_id, with_for_update=key_share)
        is None
    ):
        raise NotFoundError(ITEM_NOT_FOUND)
    if (
        flag_in.case_id is not None
        and session.get(Case, flag_in.case_id, with_for_update=key_share) is None
    ):
        raise NotFoundError(CASE_NOT_FOUND)
    flag, created = raise_flag(session, flag_in)
    if created:
        session.add(_flag_event(flag))
    session.flush()
    session.refresh(flag)
    return FlagOut(
        id=flag.id,
        case_id=flag.case_id,
        inbound_item_id=flag.inbound_item_id,
        kind=flag.kind,
        severity=flag.severity,
        created_by=flag.created_by,
        reason=flag.reason,
        created_at=flag.created_at,
        duplicate=not created,
    )


router = APIRouter(tags=["decisions"])
SessionDep = Annotated[Session, Depends(get_session)]


def _http_error(err: NotFoundError | ConflictError) -> HTTPException:
    code = status.HTTP_404_NOT_FOUND if isinstance(err, NotFoundError) else status.HTTP_409_CONFLICT
    return HTTPException(status_code=code, detail=str(err))


@router.post("/inbound/{item_id}/decision", status_code=status.HTTP_201_CREATED)
def post_decision(
    item_id: uuid.UUID, decision: DecisionIn, response: Response, session: SessionDep
) -> DecisionOut:
    """Record a decision about an email: 201 when applied, 200 when it repeats the stored one."""
    try:
        result = record_decision(session, item_id, decision)
    except (NotFoundError, ConflictError) as err:
        session.rollback()
        raise _http_error(err) from err
    session.commit()
    if result.duplicate:
        response.status_code = status.HTTP_200_OK
    return result


@router.post("/flags", status_code=status.HTTP_201_CREATED)
def post_flag(flag_in: FlagIn, response: Response, session: SessionDep) -> FlagOut:
    """Raise a flag for a human: 201 when new, 200 when the same flag is already open."""
    try:
        result = create_flag(session, flag_in)
    except NotFoundError as err:
        session.rollback()
        raise _http_error(err) from err
    session.commit()
    if result.duplicate:
        response.status_code = status.HTTP_200_OK
    return result
