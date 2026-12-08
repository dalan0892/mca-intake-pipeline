"""Implementer's own checks of decisions and flags; the acceptance tests live elsewhere."""

import threading
import time
import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, delete, func, select, text
from sqlalchemy.orm import Session

import factories
from factories import attachment, bearer, new_message_id
from mca_intake.api.decisions import (
    DecisionIn,
    FlagIn,
    FlagOut,
    StoredDecision,
    is_same_decision,
)
from mca_intake.api.inbound import InboundIn, store_inbound
from mca_intake.db.models import CaseFlag, Event, InboundItemRecord
from mca_intake.domain import Role
from mca_intake.services.decisions import create_flag, record_decision

SHA_A = "a" * 64
SHA_B = "b" * 64


def post_email(client: TestClient, **overrides: Any) -> str:
    message_id = new_message_id("x")
    body: dict[str, Any] = {
        "external_id": message_id,
        "message_id": message_id,
        "thread_key": "<thread@x>",
        "sender": "mike@broker.example",
        "attachments": [attachment("a.pdf", SHA_A, size=1), attachment("b.pdf", SHA_B, size=1)],
    }
    body.update(overrides)
    return factories.post_email(client, **body)


def decide(
    client: TestClient, item_id: str, *, role: Role, **body: Any
) -> tuple[int, dict[str, Any]]:
    response = client.post(f"/inbound/{item_id}/decision", json=body, headers=bearer(role))
    result: dict[str, Any] = response.json()
    return response.status_code, result


def count(session: Session, model: type[Any]) -> int:
    return session.execute(select(func.count()).select_from(model)).scalar_one()


def new_case(client: TestClient, session: Session) -> str:
    item_id = post_email(client)
    code, body = decide(
        client, item_id, kind="new_case", role=Role.AGENT, confidence=0.95, company="Deli Corp"
    )
    assert code == 201
    case_id: str = body["case_id"]
    return case_id


def test_repeat_needs_same_kind_and_case_except_for_new_case() -> None:
    case_id = uuid.uuid4()
    flag = DecisionIn(
        kind="flag",
        case_id=case_id,
        flag_kind="company_mismatch",
        classification="reply",
    )
    new_case = DecisionIn(kind="new_case", company="X")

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
    flag_in = FlagIn(inbound_item_id=item_id, kind="company_mismatch", severity="soft")
    results: list[FlagOut] = []
    waiter_pids: list[int] = []
    try:
        with Session(migrated_engine) as deciding:
            assert deciding.get(InboundItemRecord, item_id, with_for_update=True) is not None

            def standalone() -> None:
                with Session(migrated_engine) as other:
                    waiter_pids.append(_backend_pid(other))
                    results.append(create_flag(other, flag_in, actor=Role.HUMAN))
                    other.commit()

            thread = threading.Thread(target=standalone)
            thread.start()
            _wait_until_blocked_by(migrated_engine, _backend_pid(deciding), waiter_pids)
            decision = record_decision(
                deciding,
                item_id,
                DecisionIn(
                    kind="flag",
                    flag_kind="company_mismatch",
                    classification="new_application",
                ),
                actor=Role.AGENT,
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
