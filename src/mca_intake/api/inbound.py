"""Inbound emails: store one (deduplicated), list those without a decision, read one.

An email is a duplicate when its Message-ID is already stored (one email can reach two
mailboxes) or, without a Message-ID, when `(source, external_id)` is. A duplicate writes
nothing. Email content is untrusted data and is stored as it came.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Self

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, load_only

from mca_intake.api.deps import get_session
from mca_intake.db.models import HEADER_LENGTH, Event, InboundAttachment, InboundItemRecord
from mca_intake.domain import EventType, InboundReceivedPayload
from mca_intake.errors import ExternalIdConflictError

MESSAGE_ID_PATTERN = r"^<[^<>\s]+>$"
SHA256_PATTERN = r"^[0-9a-f]{64}$"
BIGINT_MAX = 2**63 - 1


def _fits_header_bytes(value: str) -> str:
    """Indexed identifiers are limited in UTF-8 bytes, which keeps them under the index limit."""
    if len(value.encode()) > HEADER_LENGTH:
        raise ValueError(f"must be at most {HEADER_LENGTH} bytes in UTF-8")
    return value


HeaderValue = Annotated[
    str, Field(min_length=1, max_length=HEADER_LENGTH), AfterValidator(_fits_header_bytes)
]
MessageId = Annotated[HeaderValue, Field(pattern=MESSAGE_ID_PATTERN)]
HeaderName = Annotated[str, Field(min_length=1, max_length=255)]
HeaderText = Annotated[str, Field(max_length=100_000)]


class AttachmentIn(BaseModel):
    """What is known about one attached file."""

    model_config = ConfigDict(extra="forbid")

    filename: str = Field(min_length=1, max_length=255)
    content_type: str = Field(min_length=1, max_length=255)
    size: int = Field(ge=0, le=BIGINT_MAX)
    sha256: str = Field(pattern=SHA256_PATTERN)


class InboundIn(BaseModel):
    """An inbound email as a source adapter normalized it (`adapters.base.InboundItem`)."""

    model_config = ConfigDict(extra="forbid")

    source: str = Field(min_length=1, max_length=50)
    external_id: HeaderValue
    message_id: MessageId | None = None
    in_reply_to: MessageId | None = None
    references: list[MessageId] = Field(default_factory=list, max_length=500)
    thread_key: HeaderValue | None = None
    sender: str = Field(max_length=320)
    subject: str = Field(default="", max_length=10_000)
    body: str = Field(default="", max_length=5_000_000)
    received_at: AwareDatetime
    headers: list[tuple[HeaderName, HeaderText]] = Field(default_factory=list, max_length=1000)
    attachments: list[AttachmentIn] = Field(default_factory=list, max_length=200)

    @model_validator(mode="after")
    def _no_nul_characters(self) -> Self:
        """PostgreSQL text and JSONB cannot hold U+0000, so such input is invalid."""
        if _contains_nul(self.model_dump()):
            raise ValueError("text fields must not contain NUL (U+0000) characters")
        return self


def _contains_nul(value: object) -> bool:
    if isinstance(value, str):
        return "\x00" in value
    if isinstance(value, dict):
        return any(_contains_nul(item) for item in value.values())
    if isinstance(value, list | tuple):
        return any(_contains_nul(item) for item in value)
    return False


class InboundStored(BaseModel):
    """Result of storing an email: its id, and whether it was already there."""

    id: uuid.UUID
    duplicate: bool


class AttachmentOut(BaseModel):
    """An attached file of a stored email."""

    filename: str
    content_type: str
    size: int
    sha256: str


class InboundSummary(BaseModel):
    """A stored email without its body, for lists."""

    id: uuid.UUID
    source: str
    message_id: str | None
    thread_key: str | None
    sender: str
    subject: str
    received_at: datetime


class InboundOut(InboundSummary):
    """A stored email with everything that came with it."""

    external_id: str
    in_reply_to: str | None
    references: list[str]
    body: str
    headers: list[tuple[str, str]]
    attachments: list[AttachmentOut]
    classification: str | None
    case_id: uuid.UUID | None
    created_at: datetime


@dataclass(frozen=True, slots=True)
class StoreResult:
    """Id of the stored email and whether it was a duplicate."""

    id: uuid.UUID
    duplicate: bool


def store_inbound(session: Session, email: InboundIn) -> StoreResult:
    """Store an email unless it is a duplicate; the caller commits.

    A new email gets its attachments and one `inbound_received` event. Two concurrent calls
    with the same email store it once: the second waits for the first and sees a duplicate.
    """
    item_id = uuid.uuid4()
    inserted = session.execute(
        insert(InboundItemRecord)
        .values(
            id=item_id,
            source=email.source,
            external_id=email.external_id,
            message_id=email.message_id,
            in_reply_to=email.in_reply_to,
            references=email.references,
            thread_key=email.thread_key,
            sender=email.sender,
            subject=email.subject,
            body=email.body,
            received_at=email.received_at,
            headers=[list(pair) for pair in email.headers],
        )
        .on_conflict_do_nothing()
        .returning(InboundItemRecord.id)
    ).scalar_one_or_none()
    if inserted is None:
        return StoreResult(id=_existing_id(session, email), duplicate=True)
    for position, attachment in enumerate(email.attachments):
        session.add(
            InboundAttachment(inbound_item_id=item_id, position=position, **attachment.model_dump())
        )
    session.add(
        Event(
            case_id=None,
            type=EventType.INBOUND_RECEIVED.value,
            payload=InboundReceivedPayload(inbound_item_id=item_id, source=email.source).model_dump(
                mode="json"
            ),
        )
    )
    session.flush()
    return StoreResult(id=item_id, duplicate=False)


def _existing_id(session: Session, email: InboundIn) -> uuid.UUID:
    """Id of the stored email that `email` duplicates, by source key, else by Message-ID.

    Raises:
        ExternalIdConflictError: the source key belongs to an email with another Message-ID,
            so this is not a replay but a second email the source mislabelled.
    """
    by_key = session.execute(
        select(InboundItemRecord.id, InboundItemRecord.message_id).where(
            InboundItemRecord.source == email.source,
            InboundItemRecord.external_id == email.external_id,
        )
    ).one_or_none()
    if by_key is not None:
        stored_id, stored_message_id = by_key
        if email.message_id is not None and stored_message_id != email.message_id:
            raise ExternalIdConflictError(email.external_id)
        return stored_id
    return session.scalars(
        select(InboundItemRecord.id).where(InboundItemRecord.message_id == email.message_id)
    ).one()


def list_new(session: Session, limit: int) -> list[InboundItemRecord]:
    """Emails without a decision: by `received_at`, then by arrival (`created_at`, then id)."""
    return list(
        session.scalars(
            select(InboundItemRecord)
            .options(
                load_only(
                    InboundItemRecord.source,
                    InboundItemRecord.message_id,
                    InboundItemRecord.thread_key,
                    InboundItemRecord.sender,
                    InboundItemRecord.subject,
                    InboundItemRecord.received_at,
                )
            )
            .where(InboundItemRecord.classification.is_(None))
            .order_by(
                InboundItemRecord.received_at,
                InboundItemRecord.created_at,
                InboundItemRecord.id,
            )
            .limit(limit)
        )
    )


def _summary(item: InboundItemRecord) -> InboundSummary:
    return InboundSummary(
        id=item.id,
        source=item.source,
        message_id=item.message_id,
        thread_key=item.thread_key,
        sender=item.sender,
        subject=item.subject,
        received_at=item.received_at,
    )


def _full(item: InboundItemRecord, attachments: list[InboundAttachment]) -> InboundOut:
    return InboundOut(
        **_summary(item).model_dump(),
        external_id=item.external_id,
        in_reply_to=item.in_reply_to,
        references=item.references,
        body=item.body,
        headers=[(name, value) for name, value in item.headers],
        attachments=[
            AttachmentOut(
                filename=a.filename, content_type=a.content_type, size=a.size, sha256=a.sha256
            )
            for a in attachments
        ],
        classification=item.classification,
        case_id=item.case_id,
        created_at=item.created_at,
    )


router = APIRouter(prefix="/inbound", tags=["inbound"])
SessionDep = Annotated[Session, Depends(get_session)]


@router.post("", status_code=status.HTTP_201_CREATED)
def post_inbound(email: InboundIn, response: Response, session: SessionDep) -> InboundStored:
    """Store an email: 201 when new, 200 with `duplicate: true` when already stored.

    409 when its source key is taken by an email with another Message-ID.
    """
    try:
        result = store_inbound(session, email)
    except ExternalIdConflictError as err:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="external_id is already used by an email with another Message-ID",
        ) from err
    session.commit()
    if result.duplicate:
        response.status_code = status.HTTP_200_OK
    return InboundStored(id=result.id, duplicate=result.duplicate)


@router.get("/new")
def get_new(
    session: SessionDep, limit: Annotated[int, Query(ge=1, le=500)] = 50
) -> list[InboundSummary]:
    """Emails that have no decision yet, oldest first."""
    return [_summary(item) for item in list_new(session, limit)]


@router.get("/{item_id}")
def get_one(item_id: uuid.UUID, session: SessionDep) -> InboundOut:
    """One stored email with its attachments; 404 when unknown."""
    item = session.get(InboundItemRecord, item_id)
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="inbound item not found")
    attachments = session.scalars(
        select(InboundAttachment)
        .where(InboundAttachment.inbound_item_id == item_id)
        .order_by(InboundAttachment.position)
    ).all()
    return _full(item, list(attachments))
