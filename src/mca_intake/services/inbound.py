"""Inbound emails: store one (deduplicated), list those without a decision, read one.

An email is a duplicate when its Message-ID is already stored (one email can reach two
mailboxes) or, without a Message-ID, when `(source, external_id)` is. A duplicate writes
nothing. An email that names its raw email by `raw_sha256` is stored only when that file is in
the file storage, so no row points to a missing file. Email content is untrusted data and is
stored as it came.
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Self

from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, load_only

from mca_intake.db.models import HEADER_LENGTH, InboundAttachment, InboundItemRecord
from mca_intake.domain import InboundReceivedPayload
from mca_intake.errors import ExternalIdConflictError, NotFoundError, ValidationFailed
from mca_intake.services.blobs import BlobStore
from mca_intake.services.events import record_event

MESSAGE_ID_PATTERN = r"^<[^<>\s]+>$"
SHA256_PATTERN = r"^[0-9a-f]{64}$"
BIGINT_MAX = 2**63 - 1
ITEM_NOT_FOUND = "inbound item not found"
EXTERNAL_ID_TAKEN = "external_id is already used by an email with another Message-ID"


def _fits_header_bytes(value: str) -> str:
    """Indexed identifiers are limited in UTF-8 bytes, which keeps them under the index limit."""
    if len(value.encode()) > HEADER_LENGTH:
        raise ValueError(f"must be at most {HEADER_LENGTH} bytes in UTF-8")
    return value


def _within_calendar_in_utc(value: datetime) -> datetime:
    """A time whose UTC moment is past year 9999 or before year 1 cannot be read back."""
    try:
        value.astimezone(UTC)
    except OverflowError as err:
        raise ValueError("must fall within years 1 to 9999 in UTC") from err
    return value


HeaderValue = Annotated[
    str, Field(min_length=1, max_length=HEADER_LENGTH), AfterValidator(_fits_header_bytes)
]
MessageId = Annotated[HeaderValue, Field(pattern=MESSAGE_ID_PATTERN)]
HeaderName = Annotated[str, Field(min_length=1, max_length=255)]
HeaderText = Annotated[str, Field(max_length=100_000)]
ReceivedAt = Annotated[AwareDatetime, AfterValidator(_within_calendar_in_utc)]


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
    raw_sha256: str | None = Field(default=None, pattern=SHA256_PATTERN)
    message_id: MessageId | None = None
    in_reply_to: MessageId | None = None
    references: list[MessageId] = Field(default_factory=list, max_length=500)
    thread_key: HeaderValue | None = None
    sender: str = Field(max_length=320)
    subject: str = Field(default="", max_length=10_000)
    body: str = Field(default="", max_length=5_000_000)
    received_at: ReceivedAt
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
    raw_sha256: str | None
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


def store_inbound(
    session: Session, email: InboundIn, blobs: BlobStore | None = None
) -> StoreResult:
    """Store an email unless it is a duplicate; the caller commits.

    A new email gets its attachments and one `inbound_received` event. Two concurrent calls
    with the same email store it once: the second waits for the first and sees a duplicate.
    An email with `raw_sha256` is checked first, before the duplicate lookup: its file must be
    in `blobs` (without `blobs` it cannot be found). Attachment files are not checked.

    Raises:
        ValidationFailed: the file of `raw_sha256` is not stored; nothing is written.
        StorageUnavailable: the file storage could not be read.
        ExternalIdConflictError: the source key belongs to an email with another Message-ID.
    """
    _require_raw_file(email.raw_sha256, blobs)
    item_id = uuid.uuid4()
    inserted = session.execute(
        insert(InboundItemRecord)
        .values(
            id=item_id,
            source=email.source,
            external_id=email.external_id,
            raw_sha256=email.raw_sha256,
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
    record_event(
        session, None, InboundReceivedPayload(inbound_item_id=item_id, source=email.source)
    )
    session.flush()
    return StoreResult(id=item_id, duplicate=False)


def _require_raw_file(raw_sha256: str | None, blobs: BlobStore | None) -> None:
    """Refuse a `raw_sha256` whose file is not in `blobs`; the error names the hash only.

    Raises:
        ValidationFailed: the file is not stored, or there is no file storage to look in.
        StorageUnavailable: the file storage could not be read.
    """
    if raw_sha256 is None:
        return
    if blobs is None or not blobs.exists(raw_sha256):
        raise ValidationFailed(f"raw email file {raw_sha256} is not stored")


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
            raise ExternalIdConflictError(EXTERNAL_ID_TAKEN)
        return stored_id
    return session.scalars(
        select(InboundItemRecord.id).where(InboundItemRecord.message_id == email.message_id)
    ).one()


def list_new(session: Session, limit: int) -> list[InboundSummary]:
    """Emails without a decision: by `received_at`, then by arrival (`created_at`, then id)."""
    items = session.scalars(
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
    return [_summary(item) for item in items]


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
        raw_sha256=item.raw_sha256,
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


def get_inbound(session: Session, item_id: uuid.UUID) -> InboundOut:
    """One stored email with its attachments in their order.

    Raises:
        NotFoundError: no email has this id.
    """
    item = session.get(InboundItemRecord, item_id)
    if item is None:
        raise NotFoundError(ITEM_NOT_FOUND)
    attachments = session.scalars(
        select(InboundAttachment)
        .where(InboundAttachment.inbound_item_id == item_id)
        .order_by(InboundAttachment.position)
    ).all()
    return _full(item, list(attachments))
