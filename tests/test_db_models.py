"""Constraints the database enforces on its own."""

import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import Connection, delete, func, insert, select, update
from sqlalchemy.exc import IntegrityError

from mca_intake.db.models import (
    Case,
    CaseFlag,
    CaseThread,
    Document,
    InboundAttachment,
    InboundItemRecord,
    Outbox,
)

pytestmark = pytest.mark.db

NOW = datetime(2026, 12, 5, 9, 0, tzinfo=UTC)


def _inbound(external_id: str, source: str = "gmail") -> dict[str, object]:
    return {
        "id": uuid.uuid4(),
        "source": source,
        "external_id": external_id,
        "sender": "broker@example.com",
        "received_at": NOW,
    }


def _case(conn: Connection) -> uuid.UUID:
    case_id = uuid.uuid4()
    conn.execute(insert(Case).values(id=case_id, source="gmail"))
    return case_id


def test_duplicate_inbound_item_is_rejected(db_conn: Connection) -> None:
    db_conn.execute(insert(InboundItemRecord).values(**_inbound("msg-1")))
    with pytest.raises(IntegrityError, match="uq_inbound_items_source_external_id"):
        db_conn.execute(insert(InboundItemRecord).values(**_inbound("msg-1")))


def test_same_external_id_from_another_source_is_allowed(db_conn: Connection) -> None:
    db_conn.execute(insert(InboundItemRecord).values(**_inbound("abc", source="gmail")))
    db_conn.execute(insert(InboundItemRecord).values(**_inbound("abc", source="web_form")))


def test_case_defaults(db_conn: Connection) -> None:
    case_id = _case(db_conn)
    row = db_conn.execute(Case.__table__.select().where(Case.id == case_id)).one()
    assert (row.status, row.pack) == ("new", "mca")
    assert row.created_at is not None


def test_unknown_case_status_is_rejected(db_conn: Connection) -> None:
    with pytest.raises(IntegrityError, match="ck_cases_status"):
        db_conn.execute(insert(Case).values(id=uuid.uuid4(), source="gmail", status="bogus"))


@pytest.mark.parametrize("status", ["approved", "sent"])
def test_outbox_cannot_be_approved_or_sent_without_approval(
    db_conn: Connection, status: str
) -> None:
    case_id = _case(db_conn)
    with pytest.raises(IntegrityError, match="ck_outbox_approved_before_send"):
        db_conn.execute(
            insert(Outbox).values(id=uuid.uuid4(), case_id=case_id, channel="gmail", status=status)
        )


def test_outbox_sent_with_approval_is_allowed(db_conn: Connection) -> None:
    case_id = _case(db_conn)
    db_conn.execute(
        insert(Outbox).values(
            id=uuid.uuid4(),
            case_id=case_id,
            channel="gmail",
            status="sent",
            approved_by="ops@example.com",
            approved_at=NOW,
        )
    )


# case_threads


def _thread(conn: Connection, case_id: uuid.UUID, thread_key: str = "thread-1") -> None:
    conn.execute(
        insert(CaseThread).values(
            id=uuid.uuid4(), case_id=case_id, source="gmail", thread_key=thread_key
        )
    )


def test_same_thread_twice_in_one_case_is_rejected(db_conn: Connection) -> None:
    case_id = _case(db_conn)
    _thread(db_conn, case_id)
    with pytest.raises(IntegrityError, match="uq_case_threads_case_id_source_thread_key"):
        _thread(db_conn, case_id)


def test_one_thread_can_belong_to_two_cases(db_conn: Connection) -> None:
    """A broker sends a new company into an old thread: both cases keep the thread."""
    _thread(db_conn, _case(db_conn))
    _thread(db_conn, _case(db_conn))
    count = db_conn.execute(
        select(func.count()).select_from(CaseThread).where(CaseThread.thread_key == "thread-1")
    ).scalar_one()
    assert count == 2


def test_case_can_have_several_threads(db_conn: Connection) -> None:
    case_id = _case(db_conn)
    _thread(db_conn, case_id, "thread-1")
    _thread(db_conn, case_id, "thread-2")


def test_deleting_case_deletes_its_threads(db_conn: Connection) -> None:
    case_id = _case(db_conn)
    _thread(db_conn, case_id)
    db_conn.execute(delete(Case).where(Case.id == case_id))
    assert db_conn.execute(select(func.count()).select_from(CaseThread)).scalar_one() == 0


# case_flags


def _inbound_item(conn: Connection) -> uuid.UUID:
    item_id = uuid.uuid4()
    conn.execute(insert(InboundItemRecord).values(**{**_inbound(f"msg-{item_id}"), "id": item_id}))
    return item_id


def _flag(conn: Connection, **overrides: object) -> uuid.UUID:
    flag_id = uuid.uuid4()
    values: dict[str, object] = {
        "id": flag_id,
        "kind": "company_mismatch",
        "severity": "hard",
        "created_by": "agent",
        "reason": "same thread, different company",
    }
    values.update(overrides)
    conn.execute(insert(CaseFlag).values(**values))
    return flag_id


@pytest.mark.parametrize(
    ("column", "value", "constraint"),
    [
        ("severity", "urgent", "ck_case_flags_severity"),
        ("created_by", "claude", "ck_case_flags_created_by"),
        ("kind", "", "ck_case_flags_kind_not_empty"),
    ],
)
def test_flag_with_unknown_value_is_rejected(
    db_conn: Connection, column: str, value: str, constraint: str
) -> None:
    case_id = _case(db_conn)
    with pytest.raises(IntegrityError, match=constraint):
        _flag(db_conn, case_id=case_id, **{column: value})


def test_flag_without_case_or_inbound_item_is_rejected(db_conn: Connection) -> None:
    with pytest.raises(IntegrityError, match="ck_case_flags_has_subject"):
        _flag(db_conn)


def test_flag_on_inbound_item_without_case_is_allowed(db_conn: Connection) -> None:
    """Case 10: the email is not put into the candidate case, the flag is on the email."""
    _flag(db_conn, inbound_item_id=_inbound_item(db_conn))


def test_inbound_item_with_flag_cannot_be_deleted(db_conn: Connection) -> None:
    """Deleting the email must not clear a hard flag that blocks its case."""
    item_id = _inbound_item(db_conn)
    _flag(db_conn, case_id=_case(db_conn), inbound_item_id=item_id)
    with pytest.raises(IntegrityError, match="fk_case_flags_inbound_item_id_inbound_items"):
        db_conn.execute(delete(InboundItemRecord).where(InboundItemRecord.id == item_id))


def test_flag_resolved_without_author_is_rejected(db_conn: Connection) -> None:
    with pytest.raises(IntegrityError, match="ck_case_flags_resolved_with_author"):
        _flag(db_conn, case_id=_case(db_conn), resolved_at=NOW)


def test_same_open_flag_twice_is_rejected(db_conn: Connection) -> None:
    case_id = _case(db_conn)
    _flag(db_conn, case_id=case_id)
    with pytest.raises(IntegrityError, match="uq_case_flags_open"):
        _flag(db_conn, case_id=case_id)


def test_same_open_flag_on_inbound_item_without_case_twice_is_rejected(
    db_conn: Connection,
) -> None:
    """Empty `case_id` still counts as the same flag (NULLS NOT DISTINCT)."""
    item_id = _inbound_item(db_conn)
    _flag(db_conn, inbound_item_id=item_id)
    with pytest.raises(IntegrityError, match="uq_case_flags_open"):
        _flag(db_conn, inbound_item_id=item_id)


def test_flag_of_another_kind_on_same_case_is_allowed(db_conn: Connection) -> None:
    case_id = _case(db_conn)
    _flag(db_conn, case_id=case_id)
    _flag(db_conn, case_id=case_id, kind="possible_duplicate", severity="soft")


def test_flag_can_be_raised_again_after_it_is_resolved(db_conn: Connection) -> None:
    case_id = _case(db_conn)
    flag_id = _flag(db_conn, case_id=case_id)
    db_conn.execute(
        update(CaseFlag)
        .where(CaseFlag.id == flag_id)
        .values(resolved_at=NOW, resolved_by="ops@example.com")
    )
    _flag(db_conn, case_id=case_id)


# documents


def _document(conn: Connection, case_id: uuid.UUID, sha256: str) -> None:
    conn.execute(
        insert(Document).values(
            id=uuid.uuid4(),
            case_id=case_id,
            filename="statement.pdf",
            content_type="application/pdf",
            sha256=sha256,
        )
    )


SHA = "280d5176bb45e39653af77d5c9ab49724cd4780061a915a41d6673342d43b96e"


def test_same_file_twice_in_one_case_is_rejected(db_conn: Connection) -> None:
    case_id = _case(db_conn)
    _document(db_conn, case_id, SHA)
    with pytest.raises(IntegrityError, match="uq_documents_case_id_sha256"):
        _document(db_conn, case_id, SHA)


def test_same_file_in_another_case_is_allowed(db_conn: Connection) -> None:
    _document(db_conn, _case(db_conn), SHA)
    _document(db_conn, _case(db_conn), SHA)


@pytest.mark.parametrize("sha256", [SHA.upper(), SHA[:-1], SHA[:-1] + "g", ""])
def test_malformed_sha256_is_rejected(db_conn: Connection, sha256: str) -> None:
    with pytest.raises(IntegrityError, match="ck_documents_sha256_hex"):
        _document(db_conn, _case(db_conn), sha256)


# outbox Message-ID


def _sent(conn: Connection, message_id: str | None) -> None:
    conn.execute(
        insert(Outbox).values(
            id=uuid.uuid4(),
            case_id=_case(conn),
            channel="gmail",
            status="sent",
            approved_by="ops@example.com",
            approved_at=NOW,
            message_id_header=message_id,
        )
    )


def test_outbox_message_id_is_unique(db_conn: Connection) -> None:
    message_id = "<CAKw2Rp8sJ5nB3xQ9vL1mT6yH4dF7gZ0cE2uA8kN5rW3pX9jS6Q@mail.gmail.com>"
    _sent(db_conn, message_id)
    with pytest.raises(IntegrityError, match="uq_outbox_message_id_header"):
        _sent(db_conn, message_id)


def test_outbox_drafts_without_message_id_are_allowed(db_conn: Connection) -> None:
    _sent(db_conn, None)
    _sent(db_conn, None)


# inbound_items Message-ID and attachments


def test_same_message_id_twice_is_rejected(db_conn: Connection) -> None:
    """One email that reached two mailboxes is stored once (case 18)."""
    db_conn.execute(insert(InboundItemRecord).values(**_inbound("g-105"), message_id="<m5@x>"))
    with pytest.raises(IntegrityError, match="uq_inbound_items_message_id"):
        db_conn.execute(
            insert(InboundItemRecord).values(
                **_inbound("g-206", source="gmail-2"), message_id="<m5@x>"
            )
        )


def test_inbound_items_without_message_id_are_allowed(db_conn: Connection) -> None:
    db_conn.execute(insert(InboundItemRecord).values(**_inbound("sha256:a")))
    db_conn.execute(insert(InboundItemRecord).values(**_inbound("sha256:b")))


def test_inbound_item_defaults(db_conn: Connection) -> None:
    item_id = _inbound_item(db_conn)
    row = db_conn.execute(select(InboundItemRecord).where(InboundItemRecord.id == item_id)).one()
    assert (row.references, row.headers, row.subject) == ([], [], "")


def _attachment(conn: Connection, item_id: uuid.UUID, **overrides: object) -> None:
    values: dict[str, object] = {
        "id": uuid.uuid4(),
        "inbound_item_id": item_id,
        "position": 0,
        "filename": "statement.pdf",
        "content_type": "application/pdf",
        "size": 100,
        "sha256": SHA,
    }
    values.update(overrides)
    conn.execute(insert(InboundAttachment).values(**values))


@pytest.mark.parametrize(
    ("column", "value", "constraint"),
    [
        ("sha256", SHA.upper(), "ck_inbound_attachments_sha256_hex"),
        ("size", -1, "ck_inbound_attachments_size_non_negative"),
        ("position", -1, "ck_inbound_attachments_position_non_negative"),
    ],
)
def test_attachment_with_bad_value_is_rejected(
    db_conn: Connection, column: str, value: object, constraint: str
) -> None:
    with pytest.raises(IntegrityError, match=constraint):
        _attachment(db_conn, _inbound_item(db_conn), **{column: value})


def test_two_attachments_at_one_position_are_rejected(db_conn: Connection) -> None:
    item_id = _inbound_item(db_conn)
    _attachment(db_conn, item_id)
    with pytest.raises(IntegrityError, match="uq_inbound_attachments_inbound_item_id_position"):
        _attachment(db_conn, item_id)


def test_deleting_inbound_item_deletes_its_attachments(db_conn: Connection) -> None:
    item_id = _inbound_item(db_conn)
    _attachment(db_conn, item_id)
    db_conn.execute(delete(InboundItemRecord).where(InboundItemRecord.id == item_id))
    assert db_conn.execute(select(func.count()).select_from(InboundAttachment)).scalar_one() == 0
