"""Database tables of the generic core. Nothing here is specific to MCA.

Statuses are plain strings guarded by CHECK constraints rather than PostgreSQL enums, so
adding a status later is a one-line migration.
"""

import uuid
from datetime import datetime
from typing import Any, ClassVar

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from mca_intake.domain import (
    CaseStatus,
    DecisionKind,
    EventType,
    FlagSeverity,
    OutboxStatus,
    Role,
)

# Deterministic constraint names, so Alembic can find and drop them later.
NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

# Message-IDs and ids derived from them (thread keys, external ids) can be as long as an email
# header line allows.
HEADER_LENGTH = 998

CASE_STATUSES = tuple(member.value for member in CaseStatus)
FLAG_SEVERITIES = tuple(member.value for member in FlagSeverity)
FLAG_AUTHORS = tuple(member.value for member in Role)
DECISION_KINDS = tuple(member.value for member in DecisionKind)
OUTBOX_STATUSES = tuple(member.value for member in OutboxStatus)
EVENT_TYPES = tuple(member.value for member in EventType)


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


class Base(DeclarativeBase):
    """Declarative base with the constraint naming convention and JSONB for dicts."""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)
    type_annotation_map: ClassVar[dict[Any, Any]] = {dict[str, Any]: JSONB}


class TimestampMixin:
    """`created_at` and `updated_at` columns set by the database."""

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class Case(TimestampMixin, Base):
    """One funding application, assembled from one or more inbound items."""

    __tablename__ = "cases"
    __table_args__ = (CheckConstraint(_in("status", CASE_STATUSES), name="status"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    pack: Mapped[str] = mapped_column(String(50), server_default="mca")
    status: Mapped[str] = mapped_column(String(30), server_default=CaseStatus.NEW.value, index=True)
    source: Mapped[str] = mapped_column(String(50))
    thread_key: Mapped[str | None] = mapped_column(String(HEADER_LENGTH), index=True)
    sender: Mapped[str | None] = mapped_column(String(320))
    company_name: Mapped[str | None] = mapped_column(String(255))


class InboundItemRecord(Base):
    """A stored `adapters.base.InboundItem`.

    An email is a duplicate when its `message_id` is already stored (one email can reach two
    mailboxes) or, without one, when `(source, external_id)` is. `classification` stays empty
    until a decision is recorded.
    """

    __tablename__ = "inbound_items"
    __table_args__ = (
        UniqueConstraint("source", "external_id"),
        CheckConstraint(_in("decision", DECISION_KINDS), name="decision"),
        CheckConstraint("raw_sha256 ~ '^[0-9a-f]{64}$'", name="raw_sha256_hex"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    source: Mapped[str] = mapped_column(String(50))
    external_id: Mapped[str] = mapped_column(String(HEADER_LENGTH))
    # The sha256 of the raw email in the file storage; empty for sources without a raw email.
    raw_sha256: Mapped[str | None] = mapped_column(String(64))
    message_id: Mapped[str | None] = mapped_column(String(HEADER_LENGTH), unique=True)
    in_reply_to: Mapped[str | None] = mapped_column(String(HEADER_LENGTH))
    references: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'::text[]"))
    thread_key: Mapped[str | None] = mapped_column(String(HEADER_LENGTH), index=True)
    sender: Mapped[str] = mapped_column(String(320))
    subject: Mapped[str] = mapped_column(Text, server_default="")
    body: Mapped[str] = mapped_column(Text, server_default="")
    # All top-level headers in order, as [name, value] pairs: the noise filter reads them.
    headers: Mapped[list[list[str]]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    classification: Mapped[str | None] = mapped_column(String(30))
    case_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("cases.id", ondelete="SET NULL"), index=True
    )
    # The decision recorded for this email, kept apart from flags and events that other calls
    # can add, so a repeat is recognised by what was decided, not by what exists around it.
    decision: Mapped[str | None] = mapped_column(String(20))
    decision_case_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("cases.id", ondelete="SET NULL")
    )
    decision_flag_id: Mapped[uuid.UUID | None]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class InboundAttachment(Base):
    """What is known about a file that came with an inbound item; the bytes are not stored here."""

    __tablename__ = "inbound_attachments"
    __table_args__ = (
        UniqueConstraint("inbound_item_id", "position"),
        CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="sha256_hex"),
        CheckConstraint("size >= 0", name="size_non_negative"),
        CheckConstraint("position >= 0", name="position_non_negative"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    inbound_item_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("inbound_items.id", ondelete="CASCADE")
    )
    position: Mapped[int] = mapped_column(Integer)
    filename: Mapped[str] = mapped_column(String(255))
    content_type: Mapped[str] = mapped_column(String(255))
    size: Mapped[int] = mapped_column(BigInteger)
    sha256: Mapped[str] = mapped_column(String(64), index=True)


class CaseThread(Base):
    """A thread that belongs to a case.

    A case can have several threads (a follow-up under a new subject), and one thread can
    belong to several cases (a broker sends a new company into an old thread), so a lookup
    by `thread_key` gives candidate cases, not a verdict.
    """

    __tablename__ = "case_threads"
    __table_args__ = (
        UniqueConstraint("case_id", "source", "thread_key"),
        Index("ix_case_threads_source_thread_key", "source", "thread_key"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    case_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("cases.id", ondelete="CASCADE"))
    source: Mapped[str] = mapped_column(String(50))
    thread_key: Mapped[str] = mapped_column(String(HEADER_LENGTH))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class CaseFlag(Base):
    """Something a human has to look at.

    A `hard` flag blocks anything going out for its case; a `soft` one blocks only
    follow-up requests.

    A flag is about a case, an inbound item that is not in a case yet, or both. The same
    open flag exists at most once, so raising it again changes nothing.
    """

    __tablename__ = "case_flags"
    __table_args__ = (
        CheckConstraint(_in("severity", FLAG_SEVERITIES), name="severity"),
        CheckConstraint(_in("created_by", FLAG_AUTHORS), name="created_by"),
        CheckConstraint("kind <> ''", name="kind_not_empty"),
        CheckConstraint("case_id IS NOT NULL OR inbound_item_id IS NOT NULL", name="has_subject"),
        CheckConstraint(
            "(resolved_at IS NULL) = (resolved_by IS NULL)", name="resolved_with_author"
        ),
        Index(
            "uq_case_flags_open",
            "case_id",
            "inbound_item_id",
            "kind",
            unique=True,
            postgresql_where=text("resolved_at IS NULL"),
            postgresql_nulls_not_distinct=True,
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    case_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("cases.id", ondelete="CASCADE"), index=True
    )
    # RESTRICT: deleting an email must not silently clear a flag that blocks its case.
    inbound_item_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("inbound_items.id", ondelete="RESTRICT"), index=True
    )
    kind: Mapped[str] = mapped_column(String(50))
    severity: Mapped[str] = mapped_column(String(10))
    reason: Mapped[str] = mapped_column(Text, server_default="")
    created_by: Mapped[str] = mapped_column(String(10))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolved_by: Mapped[str | None] = mapped_column(String(320))


class Document(TimestampMixin, Base):
    """A file of a case. The same content is stored once per case."""

    __tablename__ = "documents"
    __table_args__ = (
        UniqueConstraint("case_id", "sha256"),
        CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="sha256_hex"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    case_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("cases.id", ondelete="CASCADE"))
    inbound_item_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("inbound_items.id", ondelete="SET NULL")
    )
    filename: Mapped[str] = mapped_column(String(255))
    content_type: Mapped[str] = mapped_column(String(255))
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    storage_uri: Mapped[str | None] = mapped_column(Text)
    doc_type: Mapped[str | None] = mapped_column(String(50))
    extracted: Mapped[dict[str, Any] | None]


class Event(Base):
    """Append-only audit log of what happened to a case."""

    __tablename__ = "events"
    __table_args__ = (CheckConstraint(_in("type", EVENT_TYPES), name="type"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    case_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("cases.id", ondelete="CASCADE"), index=True
    )
    type: Mapped[str] = mapped_column(String(50))
    payload: Mapped[dict[str, Any]] = mapped_column(server_default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Outbox(TimestampMixin, Base):
    """Outgoing messages. The database refuses to mark one approved or sent without approval."""

    __tablename__ = "outbox"
    __table_args__ = (
        CheckConstraint(_in("status", OUTBOX_STATUSES), name="status"),
        CheckConstraint(
            "status NOT IN ('approved', 'sent') OR approved_at IS NOT NULL",
            name="approved_before_send",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    case_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("cases.id", ondelete="CASCADE"), index=True
    )
    channel: Mapped[str] = mapped_column(String(50))
    recipient: Mapped[str | None] = mapped_column(String(320))
    subject: Mapped[str] = mapped_column(String(255), server_default="")
    body: Mapped[str] = mapped_column(Text, server_default="")
    status: Mapped[str] = mapped_column(String(20), server_default=OutboxStatus.DRAFT.value)
    approved_by: Mapped[str | None] = mapped_column(String(320))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    external_id: Mapped[str | None] = mapped_column(String(255))
    # Message-ID header of the sent email: replies and auto-replies point at it in
    # In-Reply-To/References even when they land in another provider thread.
    message_id_header: Mapped[str | None] = mapped_column(String(HEADER_LENGTH), unique=True)
