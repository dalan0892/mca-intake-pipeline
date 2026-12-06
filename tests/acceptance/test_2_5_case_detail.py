"""Acceptance tests: the case detail, `GET /cases/{case_id}`.

Each test names the rule of the step's contract it checks (C1-C9) in its name or docstring.
Cases are built through `POST /inbound` and `POST /inbound/{id}/decision`; rows whose order or
state the API cannot set (creation times, resolved flags, document types) are seeded directly.
"""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from mca_intake.db.models import (
    Case,
    CaseFlag,
    CaseThread,
    Document,
    Event,
    InboundAttachment,
    InboundItemRecord,
    Outbox,
)

pytestmark = pytest.mark.db

THREAD = "<CAJ7kd9Xq3vR8nT2wL5pY1mK6hF4sD9gB3cZ7xA0eJ2uN8rQ5M4rT@mail.gmail.com>"
T0 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
APP_SHA = "1" * 64
SEP_SHA = "2" * 64
OCT_SHA = "3" * 64
NOV_SHA = "4" * 64

CASE_KEYS = {
    "case_id",
    "pack",
    "status",
    "open",
    "source",
    "thread_key",
    "sender",
    "company_name",
    "created_at",
    "updated_at",
    "threads",
    "emails",
    "documents",
    "flags",
}
EMAIL_KEYS = {"id", "sender", "subject", "received_at", "classification"}
DOCUMENT_KEYS = {
    "id",
    "inbound_item_id",
    "filename",
    "content_type",
    "sha256",
    "doc_type",
    "created_at",
}
FLAG_KEYS = {"id", "inbound_item_id", "kind", "severity", "reason", "created_by", "created_at"}


# --- helpers -------------------------------------------------------------------------------


def attachment(name: str, sha: str) -> dict[str, Any]:
    return {"filename": name, "content_type": "application/pdf", "size": 100, "sha256": sha}


def post_email(client: TestClient, **overrides: Any) -> str:
    message_id = f"<{uuid.uuid4()}@mail.gmail.com>"
    body: dict[str, Any] = {
        "source": "folder",
        "external_id": message_id,
        "message_id": message_id,
        "thread_key": THREAD,
        "sender": "mike@summitbridge.example",
        "subject": "Marbleton Deli Corp / Summit Bridge Funding / New Submission",
        "body": "BODY-TEXT-NOT-IN-CARD",
        "received_at": "2026-12-01T14:05:00Z",
        "headers": [["X-Test", "HEADER-NOT-IN-CARD"]],
        "attachments": [],
    }
    body.update(overrides)
    response = client.post("/inbound", json=body)
    assert response.status_code == 201, response.text
    item_id: str = response.json()["id"]
    return item_id


def decide(client: TestClient, item_id: str, **body: Any) -> dict[str, Any]:
    response = client.post(f"/inbound/{item_id}/decision", json=body)
    assert response.status_code == 201, response.text
    result: dict[str, Any] = response.json()
    return result


def open_case(client: TestClient, **email: Any) -> tuple[str, str]:
    """A case made by a `new_case` decision; returns the case id and the email id."""
    item_id = post_email(client, **email)
    result = decide(
        client, item_id, kind="new_case", decided_by="human", company="Marbleton Deli Corp"
    )
    return result["case_id"], item_id


def link(client: TestClient, case_id: str, **email: Any) -> str:
    item_id = post_email(client, **email)
    decide(client, item_id, kind="link", decided_by="human", case_id=case_id)
    return item_id


def add_case(session: Session, status: str = "in_progress", **fields: Any) -> str:
    case = Case(source="folder", status=status, sender="mike@summitbridge.example", **fields)
    session.add(case)
    session.commit()
    return str(case.id)


def add_flag(session: Session, case_id: str | None, **fields: Any) -> str:
    values: dict[str, Any] = {
        "kind": "missing_statement",
        "severity": "soft",
        "created_by": "filter",
        "reason": "",
    }
    values.update(fields)
    flag = CaseFlag(case_id=uuid.UUID(case_id) if case_id else None, **values)
    session.add(flag)
    session.commit()
    return str(flag.id)


def add_document(session: Session, case_id: str, **fields: Any) -> str:
    values: dict[str, Any] = {
        "filename": "doc.pdf",
        "content_type": "application/pdf",
        "sha256": uuid.uuid4().hex * 2,
    }
    values.update(fields)
    document = Document(case_id=uuid.UUID(case_id), **values)
    session.add(document)
    session.commit()
    return str(document.id)


def ordered_ids(count: int) -> list[uuid.UUID]:
    """Ids in ascending order, to check the `id` tie-break."""
    return sorted(uuid.uuid4() for _ in range(count))


def get_case(client: TestClient, case_id: str) -> dict[str, Any]:
    response = client.get(f"/cases/{case_id}")
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def ts(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def snapshot(session: Session) -> dict[str, Any]:
    session.expire_all()
    counts = {
        model.__tablename__: session.execute(select(func.count()).select_from(model)).scalar_one()
        for model in (
            Case,
            CaseThread,
            CaseFlag,
            Document,
            Event,
            InboundItemRecord,
            InboundAttachment,
            Outbox,
        )
    }
    cases = session.execute(select(Case.id, Case.status, Case.updated_at).order_by(Case.id)).all()
    return {"counts": counts, "cases": [tuple(row) for row in cases]}


# --- C1-C2: input and unknown case ---------------------------------------------------------


class TestLookup:
    @pytest.mark.parametrize("bad", ["not-a-uuid", "123", "00000000-0000-0000-0000-00000000000g"])
    def test_c1_case_id_that_is_not_a_uuid_is_422(self, client: TestClient, bad: str) -> None:
        response = client.get(f"/cases/{bad}")
        assert response.status_code == 422, response.text
        assert isinstance(response.json()["detail"], list)

    def test_c2_unknown_case_is_404(self, client: TestClient, session: Session) -> None:
        add_case(session)
        response = client.get(f"/cases/{uuid.uuid4()}")
        assert response.status_code == 404
        assert response.json() == {"detail": "case not found"}


# --- C3: the case itself -------------------------------------------------------------------


class TestCaseFields:
    def test_c3_response_has_exactly_the_contract_fields(
        self, client: TestClient, session: Session
    ) -> None:
        case_id, _ = open_case(client)
        assert set(get_case(client, case_id)) == CASE_KEYS

    def test_c3_case_fields_come_from_the_case(self, client: TestClient, session: Session) -> None:
        case_id, _ = open_case(client, source="gmail", sender="anna@broker.example")
        body = get_case(client, case_id)
        session.expire_all()
        stored = session.get(Case, uuid.UUID(case_id))
        assert stored is not None
        assert body["case_id"] == case_id
        assert body["pack"] == stored.pack
        assert body["status"] == "in_progress"
        assert body["open"] is True
        assert body["source"] == "gmail"
        assert body["thread_key"] == THREAD
        assert body["sender"] == "anna@broker.example"
        assert body["company_name"] == "Marbleton Deli Corp"
        assert ts(body["created_at"]) == stored.created_at
        assert ts(body["updated_at"]) == stored.updated_at

    def test_c3_empty_case_has_empty_lists_and_null_fields(
        self, client: TestClient, session: Session
    ) -> None:
        case_id = add_case(session, thread_key=None, company_name=None)
        body = get_case(client, case_id)
        assert body["thread_key"] is None
        assert body["company_name"] is None
        assert (body["threads"], body["emails"], body["documents"], body["flags"]) == (
            [],
            [],
            [],
            [],
        )

    @pytest.mark.parametrize(
        ("status", "is_open"),
        [
            ("new", True),
            ("in_progress", True),
            ("awaiting_client", True),
            ("needs_review", True),
            ("complete", False),
            ("closed", False),
        ],
    )
    def test_c3_open_follows_the_status(
        self, client: TestClient, session: Session, status: str, is_open: bool
    ) -> None:
        case_id = add_case(session, status=status)
        body = get_case(client, case_id)
        assert body["status"] == status
        assert body["open"] is is_open

    @pytest.mark.parametrize("status", ["complete", "closed"])
    def test_c3_closed_case_is_returned_in_full(
        self, client: TestClient, session: Session, status: str
    ) -> None:
        case_id, item_id = open_case(client, attachments=[attachment("App.pdf", APP_SHA)])
        add_flag(session, case_id)
        stored = session.get(Case, uuid.UUID(case_id))
        assert stored is not None
        stored.status = status
        session.commit()

        body = get_case(client, case_id)

        assert body["open"] is False
        assert [t["thread_key"] for t in body["threads"]] == [THREAD]
        assert [e["id"] for e in body["emails"]] == [item_id]
        assert [d["sha256"] for d in body["documents"]] == [APP_SHA]
        assert len(body["flags"]) == 1


# --- C4: threads ---------------------------------------------------------------------------


class TestThreads:
    def test_c4_threads_of_the_case(self, client: TestClient) -> None:
        case_id, _ = open_case(client)
        link(client, case_id, thread_key="<follow-up@x>", source="gmail")
        threads = get_case(client, case_id)["threads"]
        assert all(set(t) == {"source", "thread_key"} for t in threads)
        assert sorted((t["source"], t["thread_key"]) for t in threads) == [
            ("folder", THREAD),
            ("gmail", "<follow-up@x>"),
        ]

    def test_c4_threads_are_ordered_by_created_at_then_id(
        self, client: TestClient, session: Session
    ) -> None:
        case_id = add_case(session)
        first, second, third = ordered_ids(3)
        rows = [
            (third, "<late@x>", T0 + timedelta(hours=2)),
            (second, "<tie-b@x>", T0),
            (first, "<tie-a@x>", T0),
            (uuid.uuid4(), "<early@x>", T0 - timedelta(hours=1)),
        ]
        for row_id, key, created in rows:
            session.add(
                CaseThread(
                    id=row_id,
                    case_id=uuid.UUID(case_id),
                    source="folder",
                    thread_key=key,
                    created_at=created,
                )
            )
        session.commit()
        threads = get_case(client, case_id)["threads"]
        assert [t["thread_key"] for t in threads] == [
            "<early@x>",
            "<tie-a@x>",
            "<tie-b@x>",
            "<late@x>",
        ]

    def test_c4_threads_of_another_case_are_not_shown(
        self, client: TestClient, session: Session
    ) -> None:
        """One thread can belong to two cases; each card shows only its own rows."""
        old_id, _ = open_case(client)
        new_id = add_case(session)
        session.add(CaseThread(case_id=uuid.UUID(old_id), source="folder", thread_key="<x@x>"))
        session.add(CaseThread(case_id=uuid.UUID(new_id), source="folder", thread_key=THREAD))
        session.commit()
        assert [t["thread_key"] for t in get_case(client, new_id)["threads"]] == [THREAD]

    def test_c4_case_without_threads_has_empty_list(
        self, client: TestClient, session: Session
    ) -> None:
        case_id, _ = open_case(client, thread_key=None)
        assert get_case(client, case_id)["threads"] == []


# --- C5: emails ----------------------------------------------------------------------------


class TestEmails:
    def test_c5_emails_are_short_without_body_headers_or_attachments(
        self, client: TestClient
    ) -> None:
        case_id, item_id = open_case(
            client,
            subject="Marbleton Deli Corp / New Submission",
            received_at="2026-12-01T14:05:00Z",
            attachments=[attachment("App.pdf", APP_SHA)],
        )
        response = client.get(f"/cases/{case_id}")
        [email] = response.json()["emails"]
        assert set(email) == EMAIL_KEYS
        assert email["id"] == item_id
        assert email["sender"] == "mike@summitbridge.example"
        assert email["subject"] == "Marbleton Deli Corp / New Submission"
        assert ts(email["received_at"]) == datetime(2026, 12, 1, 14, 5, tzinfo=UTC)
        assert email["classification"] == "new_application"
        assert "BODY-TEXT-NOT-IN-CARD" not in response.text
        assert "HEADER-NOT-IN-CARD" not in response.text

    def test_c5_emails_are_ordered_by_received_at(self, client: TestClient) -> None:
        case_id, first = open_case(client, received_at="2026-12-01T14:05:00Z")
        late = link(client, case_id, received_at="2026-12-04T13:47:00Z")
        middle = link(client, case_id, received_at="2026-12-02T10:00:00Z")
        emails = get_case(client, case_id)["emails"]
        assert [e["id"] for e in emails] == [first, middle, late]
        assert [e["classification"] for e in emails] == ["new_application", "reply", "reply"]

    def test_c5_emails_received_at_the_same_time_are_ordered_by_id(
        self, client: TestClient, session: Session
    ) -> None:
        case_id = add_case(session)
        ids = ordered_ids(3)
        for item_id in reversed(ids):
            session.add(
                InboundItemRecord(
                    id=item_id,
                    source="folder",
                    external_id=f"<{item_id}@x>",
                    message_id=f"<{item_id}@x>",
                    sender="mike@summitbridge.example",
                    received_at=T0,
                    classification="reply",
                    case_id=uuid.UUID(case_id),
                )
            )
        session.commit()
        emails = get_case(client, case_id)["emails"]
        assert [e["id"] for e in emails] == [str(i) for i in ids]

    def test_c5_flagged_email_is_not_in_the_case(self, client: TestClient) -> None:
        case_id, first = open_case(client)
        flagged = post_email(client)
        decide(
            client,
            flagged,
            kind="flag",
            decided_by="agent",
            case_id=case_id,
            flag_kind="company_mismatch",
            classification="reply",
        )
        assert [e["id"] for e in get_case(client, case_id)["emails"]] == [first]

    def test_c5_noise_without_a_case_is_not_shown_and_noise_in_the_case_is(
        self, client: TestClient
    ) -> None:
        case_id, first = open_case(client, received_at="2026-12-01T14:05:00Z")
        loose = post_email(client, received_at="2026-12-02T09:00:00Z")
        decide(client, loose, kind="noise", decided_by="filter")
        attached = post_email(client, received_at="2026-12-03T09:00:00Z")
        decide(client, attached, kind="noise", decided_by="filter", case_id=case_id)
        emails = get_case(client, case_id)["emails"]
        assert [(e["id"], e["classification"]) for e in emails] == [
            (first, "new_application"),
            (attached, "noise"),
        ]

    def test_c5_emails_of_another_case_are_not_shown(
        self, client: TestClient, session: Session
    ) -> None:
        case_id, first = open_case(client)
        other_id, _ = open_case(client)
        link(client, other_id)
        assert [e["id"] for e in get_case(client, case_id)["emails"]] == [first]


# --- C6: documents -------------------------------------------------------------------------


class TestDocuments:
    def test_c6_documents_of_the_case_with_the_contract_fields(
        self, client: TestClient, session: Session
    ) -> None:
        case_id, item_id = open_case(client, attachments=[attachment("App.pdf", APP_SHA)])
        session.expire_all()
        stored = session.scalars(
            select(Document).where(Document.case_id == uuid.UUID(case_id))
        ).one()
        stored.doc_type = "application"
        stored.storage_uri = "drive://STORAGE-NOT-IN-CARD"
        stored.extracted = {"secret": "EXTRACTED-NOT-IN-CARD"}
        session.commit()

        response = client.get(f"/cases/{case_id}")

        [document] = response.json()["documents"]
        assert set(document) == DOCUMENT_KEYS
        assert document["id"] == str(stored.id)
        assert document["inbound_item_id"] == item_id
        assert document["filename"] == "App.pdf"
        assert document["content_type"] == "application/pdf"
        assert document["sha256"] == APP_SHA
        assert document["doc_type"] == "application"
        assert ts(document["created_at"]) == stored.created_at
        assert "STORAGE-NOT-IN-CARD" not in response.text
        assert "EXTRACTED-NOT-IN-CARD" not in response.text

    def test_c6_documents_from_every_email_of_the_case(self, client: TestClient) -> None:
        """Cases 1 and 2: three files with the submission, the November statement later."""
        case_id, first = open_case(
            client,
            attachments=[
                attachment("App.pdf", APP_SHA),
                attachment("Sep.pdf", SEP_SHA),
                attachment("Oct.pdf", OCT_SHA),
            ],
        )
        reply = link(client, case_id, attachments=[attachment("Nov.pdf", NOV_SHA)])
        documents = get_case(client, case_id)["documents"]
        assert sorted((d["sha256"], d["inbound_item_id"]) for d in documents) == [
            (APP_SHA, first),
            (SEP_SHA, first),
            (OCT_SHA, first),
            (NOV_SHA, reply),
        ]
        assert all(d["doc_type"] is None for d in documents)

    def test_c6_documents_are_ordered_by_created_at_then_id(
        self, client: TestClient, session: Session
    ) -> None:
        case_id = add_case(session)
        first, second = ordered_ids(2)
        add_document(session, case_id, filename="late.pdf", created_at=T0 + timedelta(days=1))
        add_document(session, case_id, id=second, filename="tie-b.pdf", created_at=T0)
        add_document(session, case_id, id=first, filename="tie-a.pdf", created_at=T0)
        add_document(session, case_id, filename="early.pdf", created_at=T0 - timedelta(days=1))
        documents = get_case(client, case_id)["documents"]
        assert [d["filename"] for d in documents] == [
            "early.pdf",
            "tie-a.pdf",
            "tie-b.pdf",
            "late.pdf",
        ]

    def test_c6_documents_of_another_case_are_not_shown(
        self, client: TestClient, session: Session
    ) -> None:
        case_id = add_case(session)
        other_id = add_case(session)
        add_document(session, other_id, sha256=APP_SHA)
        assert get_case(client, case_id)["documents"] == []

    def test_c6_document_without_email_has_null_inbound_item_id(
        self, client: TestClient, session: Session
    ) -> None:
        case_id = add_case(session)
        add_document(session, case_id)
        [document] = get_case(client, case_id)["documents"]
        assert document["inbound_item_id"] is None


# --- C7: flags -----------------------------------------------------------------------------


class TestFlags:
    def test_c7_open_flag_of_the_case_with_the_contract_fields(
        self, client: TestClient, session: Session
    ) -> None:
        case_id, item_id = open_case(client)
        response = client.post(
            "/flags",
            json={
                "case_id": case_id,
                "inbound_item_id": item_id,
                "kind": "missing_statement",
                "severity": "soft",
                "created_by": "agent",
                "reason": "November statement missing",
            },
        )
        assert response.status_code == 201, response.text
        created = response.json()

        [flag] = get_case(client, case_id)["flags"]

        assert set(flag) == FLAG_KEYS
        assert flag["id"] == created["id"]
        assert flag["inbound_item_id"] == item_id
        assert flag["kind"] == "missing_statement"
        assert flag["severity"] == "soft"
        assert flag["reason"] == "November statement missing"
        assert flag["created_by"] == "agent"
        assert ts(flag["created_at"]) == ts(created["created_at"])

    def test_c7_flag_raised_by_a_decision_with_the_case_is_shown(self, client: TestClient) -> None:
        case_id, _ = open_case(client)
        other = post_email(client)
        result = decide(
            client,
            other,
            kind="flag",
            decided_by="agent",
            case_id=case_id,
            flag_kind="company_mismatch",
            classification="reply",
            reason="different company",
        )
        [flag] = get_case(client, case_id)["flags"]
        assert flag["id"] == result["flag_id"]
        assert (flag["kind"], flag["severity"], flag["inbound_item_id"]) == (
            "company_mismatch",
            "hard",
            other,
        )

    def test_c7_resolved_flags_are_not_shown(self, client: TestClient, session: Session) -> None:
        case_id = add_case(session)
        open_id = add_flag(session, case_id, kind="still_open")
        add_flag(
            session,
            case_id,
            kind="done",
            resolved_at=T0,
            resolved_by="reviewer@example.com",
        )
        assert [f["id"] for f in get_case(client, case_id)["flags"]] == [open_id]

    def test_c7_flag_only_on_an_email_is_not_shown(self, client: TestClient) -> None:
        case_id, item_id = open_case(client)
        response = client.post(
            "/flags",
            json={
                "inbound_item_id": item_id,
                "kind": "suspicious_instructions",
                "severity": "hard",
                "created_by": "filter",
            },
        )
        assert response.status_code == 201, response.text
        assert get_case(client, case_id)["flags"] == []

    def test_c7_flags_of_another_case_are_not_shown(
        self, client: TestClient, session: Session
    ) -> None:
        case_id = add_case(session)
        other_id = add_case(session)
        add_flag(session, other_id)
        assert get_case(client, case_id)["flags"] == []

    def test_c7_hard_flags_first_then_soft_each_by_created_at_then_id(
        self, client: TestClient, session: Session
    ) -> None:
        case_id = add_case(session)
        first, second = ordered_ids(2)
        add_flag(session, case_id, kind="soft-early", created_at=T0 - timedelta(days=2))
        add_flag(session, case_id, kind="hard-late", severity="hard", created_at=T0)
        add_flag(session, case_id, kind="soft-late", created_at=T0 + timedelta(days=1))
        add_flag(
            session,
            case_id,
            id=second,
            kind="hard-tie-b",
            severity="hard",
            created_at=T0 - timedelta(days=1),
        )
        add_flag(
            session,
            case_id,
            id=first,
            kind="hard-tie-a",
            severity="hard",
            created_at=T0 - timedelta(days=1),
        )
        flags = get_case(client, case_id)["flags"]
        assert [f["kind"] for f in flags] == [
            "hard-tie-a",
            "hard-tie-b",
            "hard-late",
            "soft-early",
            "soft-late",
        ]


# --- C8: read only -------------------------------------------------------------------------


class TestReadOnly:
    def test_c8_reading_a_case_changes_nothing(self, client: TestClient, session: Session) -> None:
        case_id, item_id = open_case(client, attachments=[attachment("App.pdf", APP_SHA)])
        link(client, case_id, attachments=[attachment("Nov.pdf", NOV_SHA)])
        add_flag(session, case_id, inbound_item_id=uuid.UUID(item_id))
        before = snapshot(session)

        get_case(client, case_id)
        get_case(client, case_id)

        assert snapshot(session) == before

    def test_c8_errors_change_nothing(self, client: TestClient, session: Session) -> None:
        add_case(session)
        before = snapshot(session)
        assert client.get(f"/cases/{uuid.uuid4()}").status_code == 404
        assert client.get("/cases/not-a-uuid").status_code == 422
        assert snapshot(session) == before

    def test_c8_reading_does_not_touch_updated_at(
        self, client: TestClient, session: Session
    ) -> None:
        case_id = add_case(session, updated_at=T0)
        body = get_case(client, case_id)
        assert ts(body["updated_at"]) == T0
        session.expire_all()
        stored = session.get(Case, uuid.UUID(case_id))
        assert stored is not None
        assert stored.updated_at == T0


# --- C9: no pagination ---------------------------------------------------------------------


class TestNoPagination:
    def test_c9_every_email_document_and_flag_is_returned(
        self, client: TestClient, session: Session
    ) -> None:
        case_id = add_case(session)
        for n in range(120):
            add_document(session, case_id, filename=f"doc-{n:03}.pdf")
        for n in range(60):
            session.add(
                InboundItemRecord(
                    source="folder",
                    external_id=f"<bulk-{n}-{uuid.uuid4()}@x>",
                    sender="mike@summitbridge.example",
                    received_at=T0 + timedelta(minutes=n),
                    classification="reply",
                    case_id=uuid.UUID(case_id),
                )
            )
        for n in range(60):
            session.add(
                CaseFlag(
                    case_id=uuid.UUID(case_id), kind=f"k{n}", severity="soft", created_by="filter"
                )
            )
        session.commit()

        body = get_case(client, case_id)

        assert len(body["documents"]) == 120
        assert len(body["emails"]) == 60
        assert len(body["flags"]) == 60

    def test_c9_paging_parameters_do_not_cut_the_lists(
        self, client: TestClient, session: Session
    ) -> None:
        case_id = add_case(session)
        for n in range(5):
            add_document(session, case_id, filename=f"doc-{n}.pdf")
        response = client.get(f"/cases/{case_id}", params={"limit": 1, "offset": 2, "page": 2})
        assert response.status_code == 200, response.text
        assert len(response.json()["documents"]) == 5
