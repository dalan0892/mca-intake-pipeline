"""Implementer's own checks of decisions and flags; the acceptance tests live elsewhere."""

import threading
import time
import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, delete, func, select, text
from sqlalchemy.orm import Session

from mca_intake.api.decisions import (
    DecisionIn,
    FlagIn,
    FlagOut,
    StoredDecision,
    create_flag,
    is_same_decision,
    record_decision,
)
from mca_intake.api.inbound import InboundIn, store_inbound
from mca_intake.db.models import Case, CaseFlag, CaseThread, Document, Event, InboundItemRecord

SHA_A = "a" * 64
SHA_B = "b" * 64


def post_email(client: TestClient, **overrides: Any) -> str:
    message_id = f"<{uuid.uuid4()}@x>"
    body: dict[str, Any] = {
        "source": "folder",
        "external_id": message_id,
        "message_id": message_id,
        "thread_key": "<thread@x>",
        "sender": "mike@broker.example",
        "received_at": "2026-12-04T13:47:00Z",
        "attachments": [
            {"filename": "a.pdf", "content_type": "application/pdf", "size": 1, "sha256": SHA_A},
            {"filename": "b.pdf", "content_type": "application/pdf", "size": 1, "sha256": SHA_B},
        ],
    }
    body.update(overrides)
    response = client.post("/inbound", json=body)
    assert response.status_code == 201
    item_id: str = response.json()["id"]
    return item_id


def decide(client: TestClient, item_id: str, **body: Any) -> tuple[int, dict[str, Any]]:
    response = client.post(f"/inbound/{item_id}/decision", json=body)
    result: dict[str, Any] = response.json()
    return response.status_code, result


def count(session: Session, model: type[Any]) -> int:
    return session.execute(select(func.count()).select_from(model)).scalar_one()


def new_case(client: TestClient, session: Session) -> str:
    item_id = post_email(client)
    code, body = decide(
        client, item_id, kind="new_case", decided_by="agent", confidence=0.95, company="Deli Corp"
    )
    assert code == 201
    case_id: str = body["case_id"]
    return case_id


@pytest.mark.db
class TestDecisions:
    def test_new_case_creates_case_thread_documents_and_event(
        self, client: TestClient, session: Session
    ) -> None:
        case_id = new_case(client, session)

        case = session.get(Case, uuid.UUID(case_id))
        assert case is not None
        assert (case.status, case.company_name) == ("in_progress", "Deli Corp")
        assert count(session, CaseThread) == 1
        assert count(session, Document) == 2
        assert session.scalars(select(Event.type).order_by(Event.id)).all() == [
            "inbound_received",
            "case_created",
        ]

    def test_link_moves_awaiting_case_and_skips_known_file(
        self, client: TestClient, session: Session
    ) -> None:
        case_id = new_case(client, session)
        case = session.get(Case, uuid.UUID(case_id))
        assert case is not None
        case.status = "awaiting_client"
        session.flush()
        reply = post_email(client, thread_key="<other@x>")

        code, body = decide(
            client, reply, kind="link", decided_by="agent", confidence=0.9, case_id=case_id
        )

        assert (code, body["classification"], body["case_id"]) == (201, "reply", case_id)
        session.refresh(case)
        assert case.status == "in_progress"
        assert count(session, Document) == 2
        assert count(session, CaseThread) == 2

    def test_repeat_is_200_and_other_decision_is_409(
        self, client: TestClient, session: Session
    ) -> None:
        case_id = new_case(client, session)
        reply = post_email(client)
        first = decide(client, reply, kind="link", decided_by="human", case_id=case_id)
        events = count(session, Event)

        again = decide(client, reply, kind="link", decided_by="human", case_id=case_id)
        other = decide(client, reply, kind="noise", decided_by="filter")

        assert first[0] == 201
        assert again == (200, {**first[1], "duplicate": True})
        assert other == (409, {"detail": "inbound item already has another decision"})
        assert count(session, Event) == events

    def test_link_to_closed_case_is_409(self, client: TestClient, session: Session) -> None:
        case_id = new_case(client, session)
        case = session.get(Case, uuid.UUID(case_id))
        assert case is not None
        case.status = "complete"
        session.flush()

        code, body = decide(
            client, post_email(client), kind="link", decided_by="human", case_id=case_id
        )

        assert (code, body) == (409, {"detail": "case is closed"})

    def test_flag_keeps_email_out_and_flags_case_and_email(
        self, client: TestClient, session: Session
    ) -> None:
        case_id = new_case(client, session)
        item_id = post_email(client)

        code, body = decide(
            client,
            item_id,
            kind="flag",
            decided_by="agent",
            case_id=case_id,
            flag_kind="company_mismatch",
            classification="new_application",
        )

        assert (code, body["case_id"], body["classification"]) == (201, None, "new_application")
        flag = session.get(CaseFlag, uuid.UUID(body["flag_id"]))
        assert flag is not None
        assert (str(flag.case_id), str(flag.inbound_item_id), flag.severity) == (
            case_id,
            item_id,
            "hard",
        )
        again = decide(
            client,
            item_id,
            kind="flag",
            decided_by="agent",
            case_id=case_id,
            flag_kind="company_mismatch",
            classification="new_application",
        )
        assert again == (200, {**body, "duplicate": True})

    def test_noise_keeps_case_status_and_adds_no_documents(
        self, client: TestClient, session: Session
    ) -> None:
        case_id = new_case(client, session)
        documents = count(session, Document)

        code, body = decide(
            client, post_email(client), kind="noise", decided_by="filter", case_id=case_id
        )

        assert (code, body["case_id"], body["classification"]) == (201, case_id, "noise")
        assert count(session, Document) == documents

    def test_unknown_email_and_case_are_404(self, client: TestClient) -> None:
        missing = str(uuid.uuid4())
        assert decide(client, missing, kind="noise", decided_by="filter") == (
            404,
            {"detail": "inbound item not found"},
        )
        assert decide(
            client, post_email(client), kind="link", decided_by="human", case_id=missing
        ) == (404, {"detail": "case not found"})

    @pytest.mark.parametrize(
        "body",
        [
            pytest.param({"kind": "link", "decided_by": "human"}, id="link-without-case"),
            pytest.param({"kind": "new_case", "decided_by": "human"}, id="new-case-no-company"),
            pytest.param(
                {"kind": "new_case", "decided_by": "agent", "company": "X", "confidence": 0.7},
                id="agent-below-threshold",
            ),
            pytest.param({"kind": "flag", "decided_by": "agent"}, id="flag-without-kind"),
            pytest.param(
                {"kind": "noise", "decided_by": "filter", "flag_kind": "x"}, id="foreign-field"
            ),
            pytest.param({"kind": "noise", "decided_by": "filter", "x": 1}, id="unknown-field"),
        ],
    )
    def test_invalid_decision_is_422(self, client: TestClient, body: dict[str, Any]) -> None:
        assert decide(client, post_email(client), **body)[0] == 422


@pytest.mark.db
class TestFlags:
    def test_flag_decision_hardens_an_open_soft_flag_and_ignores_later_flags(
        self, client: TestClient, session: Session
    ) -> None:
        case_id = new_case(client, session)
        other_case = new_case(client, session)
        item_id = post_email(client)
        soft = {"case_id": case_id, "inbound_item_id": item_id, "kind": "company_mismatch"}
        standalone = {**soft, "severity": "soft", "created_by": "human"}
        assert client.post("/flags", json=standalone).json()["severity"] == "soft"
        assert (
            client.post("/flags", json={**standalone, "severity": "hard"}).json()["severity"]
            == "soft"
        )
        decision = {
            "kind": "flag",
            "decided_by": "agent",
            "case_id": case_id,
            "flag_kind": "company_mismatch",
            "classification": "reply",
        }

        code, body = decide(client, item_id, **decision)
        client.post(
            "/flags",
            json={**soft, "case_id": other_case, "severity": "hard", "created_by": "human"},
        )

        flag = session.get(CaseFlag, uuid.UUID(body["flag_id"]))
        assert flag is not None
        session.refresh(flag)
        assert (code, flag.severity) == (201, "hard")
        assert decide(client, item_id, **decision) == (200, {**body, "duplicate": True})
        assert decide(client, item_id, **{**decision, "case_id": other_case})[0] == 409

    def test_flag_decision_on_existing_flag_writes_its_event_once(
        self, client: TestClient, session: Session
    ) -> None:
        item_id = post_email(client)
        standalone = {"inbound_item_id": item_id, "kind": "x", "severity": "soft"}
        client.post("/flags", json={**standalone, "created_by": "human"})
        decision = {
            "kind": "flag",
            "decided_by": "agent",
            "confidence": 0.6,
            "reason": "unsure",
            "flag_kind": "x",
            "classification": "reply",
        }

        decide(client, item_id, **decision)
        decide(client, item_id, **decision)

        payloads = session.scalars(
            select(Event.payload).where(Event.type == "flag_raised").order_by(Event.id)
        ).all()
        assert [p.get("decided_by") for p in payloads] == [None, "agent"]
        assert (payloads[1]["confidence"], payloads[1]["reason"]) == (0.6, "unsure")

    def test_same_open_flag_is_not_doubled(self, client: TestClient, session: Session) -> None:
        case_id = new_case(client, session)
        flag = {"case_id": case_id, "kind": "x", "severity": "soft", "created_by": "human"}

        first = client.post("/flags", json=flag)
        second = client.post("/flags", json={**flag, "severity": "hard", "reason": "again"})

        assert (first.status_code, second.status_code) == (201, 200)
        assert second.json() == {**first.json(), "duplicate": True}
        assert count(session, CaseFlag) == 1
        assert session.scalars(select(Event.type).where(Event.type == "flag_raised")).all() == [
            "flag_raised"
        ]

    def test_flag_needs_a_subject_and_known_ids(self, client: TestClient) -> None:
        base = {"kind": "x", "severity": "soft", "created_by": "human"}
        assert client.post("/flags", json=base).status_code == 422
        missing = client.post("/flags", json={**base, "inbound_item_id": str(uuid.uuid4())})
        assert (missing.status_code, missing.json()) == (
            404,
            {"detail": "inbound item not found"},
        )


def test_repeat_needs_same_kind_and_case_except_for_new_case() -> None:
    case_id = uuid.uuid4()
    flag = DecisionIn(
        kind="flag",
        decided_by="agent",
        case_id=case_id,
        flag_kind="company_mismatch",
        classification="reply",
    )
    new_case = DecisionIn(kind="new_case", decided_by="human", company="X")

    assert is_same_decision(flag, StoredDecision("flag", case_id))
    assert not is_same_decision(flag, StoredDecision("flag", uuid.uuid4()))
    assert not is_same_decision(flag, StoredDecision("link", case_id))
    assert is_same_decision(new_case, StoredDecision("new_case", uuid.uuid4()))


def _wait_until_blocked_by(engine: Engine, blocker_pid: int, waiter_pids: list[int]) -> None:
    deadline = time.monotonic() + 10
    with engine.connect() as conn:
        while time.monotonic() < deadline:
            if waiter_pids:
                blocked = conn.execute(
                    text("SELECT :blocker = ANY(pg_blocking_pids(:waiter))"),
                    {"blocker": blocker_pid, "waiter": waiter_pids[0]},
                ).scalar_one()
                conn.rollback()
                if blocked:
                    return
            time.sleep(0.02)
    pytest.fail("the standalone flag never waited for the decision")


def _backend_pid(session: Session) -> int:
    pid: int = session.execute(text("SELECT pg_backend_pid()")).scalar_one()
    return pid


@pytest.mark.db
def test_standalone_flag_waits_for_concurrent_flag_decision_without_deadlock(
    migrated_engine: Engine,
) -> None:
    """POST /flags locks the email first, so a flag decision on it finishes, then a duplicate."""
    message_id = f"<lock-{uuid.uuid4()}@x>"
    with Session(migrated_engine) as setup:
        item_id = store_inbound(
            setup,
            InboundIn.model_validate(
                {
                    "source": "folder",
                    "external_id": message_id,
                    "message_id": message_id,
                    "sender": "mike@broker.example",
                    "received_at": "2026-12-04T13:47:00Z",
                }
            ),
        ).id
        setup.commit()
    flag_in = FlagIn(
        inbound_item_id=item_id, kind="company_mismatch", severity="soft", created_by="human"
    )
    results: list[FlagOut] = []
    waiter_pids: list[int] = []
    try:
        with Session(migrated_engine) as deciding:
            assert deciding.get(InboundItemRecord, item_id, with_for_update=True) is not None

            def standalone() -> None:
                with Session(migrated_engine) as other:
                    waiter_pids.append(_backend_pid(other))
                    results.append(create_flag(other, flag_in))
                    other.commit()

            thread = threading.Thread(target=standalone)
            thread.start()
            _wait_until_blocked_by(migrated_engine, _backend_pid(deciding), waiter_pids)
            decision = record_decision(
                deciding,
                item_id,
                DecisionIn(
                    kind="flag",
                    decided_by="agent",
                    flag_kind="company_mismatch",
                    classification="new_application",
                ),
            )
            deciding.commit()
            thread.join(timeout=10)

        assert [(r.id, r.severity, r.duplicate) for r in results] == [
            (decision.flag_id, "hard", True)
        ]
    finally:
        with migrated_engine.begin() as conn:
            conn.execute(delete(CaseFlag).where(CaseFlag.inbound_item_id == item_id))
            conn.execute(
                delete(Event).where(Event.payload["inbound_item_id"].astext == str(item_id))
            )
            conn.execute(delete(InboundItemRecord).where(InboundItemRecord.id == item_id))
