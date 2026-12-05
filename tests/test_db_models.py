"""Constraints the database enforces on its own."""

import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import Connection, insert
from sqlalchemy.exc import IntegrityError

from mca_intake.db.models import Case, InboundItemRecord, Outbox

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
