"""Decisions about inbound emails, and flags for a human.

A decision is recorded once per email: repeating it changes nothing, a different one is a
conflict. Every change of a call happens in one transaction, and every decision writes an event.
The reason text comes from a model or a person and is stored as data, never logged.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Literal, Self

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, ConfigDict, Field, model_validator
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
from mca_intake.errors import ConflictError, NotFoundError

CONFIDENCE_THRESHOLD = 0.8
ITEM_NOT_FOUND = "inbound item not found"
CASE_NOT_FOUND = "case not found"

DecisionKind = Literal["link", "new_case", "noise", "flag"]
Author = Literal["filter", "agent", "human"]


class DecisionIn(BaseModel):
    """A decision about one email; which fields apply depends on `kind`."""

    model_config = ConfigDict(extra="forbid")

    kind: DecisionKind
    decided_by: Author
    reason: str = Field(default="", max_length=2000)
    confidence: float | None = Field(default=None, ge=0, le=1)
    case_id: uuid.UUID | None = None
    company: str | None = Field(default=None, min_length=1, max_length=255)
    previous_case_id: uuid.UUID | None = None
    classification: Literal["new_application", "reply"] | None = None
    flag_kind: str | None = Field(default=None, min_length=1, max_length=50)

    @model_validator(mode="after")
    def _fields_fit_kind(self) -> Self:
        for problem in decision_input_problems(self):
            raise ValueError(problem)
        return self


def decision_input_problems(decision: DecisionIn) -> list[str]:
    """Why the fields of a decision do not fit its kind; empty when they do."""
    problems: list[str] = []
    if decision.kind == "link" and decision.case_id is None:
        problems.append("link needs case_id")
    if decision.kind == "new_case":
        if decision.company is None:
            problems.append("new_case needs company")
        if decision.case_id is not None:
            problems.append("new_case takes no case_id")
    if decision.kind == "flag" and (decision.flag_kind is None or decision.classification is None):
        problems.append("flag needs flag_kind and classification")
    if decision.kind != "new_case" and decision.previous_case_id is not None:
        problems.append("previous_case_id is only for new_case")
    if decision.kind != "flag" and (
        decision.flag_kind is not None or decision.classification is not None
    ):
        problems.append("flag_kind and classification are only for flag")
    if (
        decision.decided_by == "agent"
        and decision.kind in ("link", "new_case")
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
    severity: Literal["soft", "hard"]
    created_by: Author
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
    """What an email's stored state says was decided about it."""

    kind: DecisionKind
    case_id: uuid.UUID | None


def stored_decision(
    classification: str | None, case_id: uuid.UUID | None, flag_case_ids: list[uuid.UUID | None]
) -> list[StoredDecision]:
    """Decisions the stored state of an email matches; empty when it has none.

    A flagged email has no case, so its target is the case of one of its flags.
    """
    if classification is None:
        return []
    if classification == "noise":
        return [StoredDecision("noise", case_id)]
    if case_id is not None:
        kind: DecisionKind = "link" if classification == "reply" else "new_case"
        return [StoredDecision(kind, case_id if kind == "link" else None)]
    return [StoredDecision("flag", flag_case) for flag_case in flag_case_ids]


def is_same_decision(request: DecisionIn, stored: list[StoredDecision]) -> bool:
    """Whether the request repeats the stored decision: same kind and same case."""
    target = None if request.kind == "new_case" else request.case_id
    return StoredDecision(request.kind, target) in stored


def _decision_event(
    case_id: uuid.UUID | None, event_type: str, item_id: uuid.UUID, decision: DecisionIn
) -> Event:
    return Event(
        case_id=case_id,
        type=event_type,
        payload={
            "inbound_item_id": str(item_id),
            "decision": decision.kind,
            "decided_by": decision.decided_by,
            "confidence": decision.confidence,
            "reason": decision.reason,
        },
    )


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
    return Event(
        case_id=flag.case_id,
        type="flag_raised",
        payload={
            "flag_id": str(flag.id),
            "inbound_item_id": None if flag.inbound_item_id is None else str(flag.inbound_item_id),
            "kind": flag.kind,
            "severity": flag.severity,
            "created_by": flag.created_by,
        },
    )


def _flag_case_ids(session: Session, item_id: uuid.UUID) -> list[uuid.UUID | None]:
    return list(
        session.scalars(
            select(CaseFlag.case_id)
            .where(CaseFlag.inbound_item_id == item_id)
            .order_by(CaseFlag.created_at, CaseFlag.id)
        )
    )


def _flag_of(session: Session, item_id: uuid.UUID, case_id: uuid.UUID | None) -> uuid.UUID:
    return session.scalars(
        select(CaseFlag.id)
        .where(
            CaseFlag.inbound_item_id == item_id,
            CaseFlag.case_id.is_not_distinct_from(case_id),
        )
        .order_by(CaseFlag.created_at, CaseFlag.id)
        .limit(1)
    ).one()


def _repeat(session: Session, item: InboundItemRecord, decision: DecisionIn) -> DecisionOut:
    flag_id = _flag_of(session, item.id, decision.case_id) if decision.kind == "flag" else None
    return DecisionOut(
        inbound_item_id=item.id,
        kind=decision.kind,
        classification=item.classification or "",
        case_id=item.case_id,
        flag_id=flag_id,
        duplicate=True,
    )


def _link(session: Session, item: InboundItemRecord, case: Case, decision: DecisionIn) -> None:
    item.case_id = case.id
    item.classification = "reply"
    _add_thread(session, case.id, item)
    _add_documents(session, case.id, item)
    if case.status == "awaiting_client":
        case.status = "in_progress"
    session.add(_decision_event(case.id, "case_linked", item.id, decision))


def _new_case(session: Session, item: InboundItemRecord, decision: DecisionIn) -> uuid.UUID:
    case = Case(
        id=uuid.uuid4(),
        status="in_progress",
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
    item.classification = "new_application"
    event = _decision_event(case.id, "case_created", item.id, decision)
    previous = None if decision.previous_case_id is None else str(decision.previous_case_id)
    event.payload = {**event.payload, "previous_case_id": previous}
    session.add(event)
    return case.id


def _flag(session: Session, item: InboundItemRecord, decision: DecisionIn) -> uuid.UUID:
    item.classification = decision.classification
    flag_in = FlagIn(
        case_id=decision.case_id,
        inbound_item_id=item.id,
        kind=decision.flag_kind or "",
        severity="hard",
        created_by=decision.decided_by,
        reason=decision.reason,
    )
    flag, created = raise_flag(session, flag_in)
    if created:
        event = _decision_event(flag.case_id, "flag_raised", item.id, decision)
        event.payload = {**event.payload, "flag_id": str(flag.id), "kind": flag.kind}
        session.add(event)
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
    stored = stored_decision(item.classification, item.case_id, _flag_case_ids(session, item.id))
    if stored:
        if is_same_decision(decision, stored):
            return _repeat(session, item, decision)
        raise ConflictError("inbound item already has another decision")
    flag_id = None
    if decision.kind == "link":
        if case is None:
            raise NotFoundError(CASE_NOT_FOUND)
        if not is_open(case.status):
            raise ConflictError("case is closed")
        _link(session, item, case, decision)
    elif decision.kind == "new_case":
        _new_case(session, item, decision)
    elif decision.kind == "noise":
        item.classification = "noise"
        item.case_id = decision.case_id
        session.add(_decision_event(decision.case_id, "noise_received", item.id, decision))
    else:
        flag_id = _flag(session, item, decision)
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
    if flag_in.case_id is not None and session.get(Case, flag_in.case_id) is None:
        raise NotFoundError(CASE_NOT_FOUND)
    if (
        flag_in.inbound_item_id is not None
        and session.get(InboundItemRecord, flag_in.inbound_item_id) is None
    ):
        raise NotFoundError(ITEM_NOT_FOUND)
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
