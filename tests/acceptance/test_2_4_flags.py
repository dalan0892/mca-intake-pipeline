"""Acceptance tests: raising a flag for a human, `POST /flags`.

Each test names the rule of the step's contract it checks (B) in its name or docstring.
"""

import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from httpx import Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from mca_intake.db.models import Case, CaseFlag, Event, InboundItemRecord

pytestmark = pytest.mark.db


def add_case(session: Session, status: str = "in_progress") -> str:
    case = Case(source="folder", status=status, sender="mike@summitbridge.example")
    session.add(case)
    session.commit()
    return str(case.id)


def add_email(session: Session) -> str:
    message_id = f"<{uuid.uuid4()}@mail.gmail.com>"
    record = InboundItemRecord(
        source="folder",
        external_id=message_id,
        message_id=message_id,
        sender="mike@summitbridge.example",
        received_at=datetime(2026, 12, 4, tzinfo=UTC),
    )
    session.add(record)
    session.commit()
    return str(record.id)


def raise_flag(client: TestClient, **overrides: Any) -> Response:
    body: dict[str, Any] = {
        "case_id": None,
        "inbound_item_id": None,
        "kind": "missing_statement",
        "severity": "soft",
        "created_by": "filter",
        "reason": "November statement missing",
    }
    body.update(overrides)
    response: Response = client.post("/flags", json=body)
    return response


def all_flags(session: Session) -> list[CaseFlag]:
    session.expire_all()
    return list(session.scalars(select(CaseFlag).order_by(CaseFlag.created_at, CaseFlag.id)))


def flag_events(session: Session) -> list[Event]:
    session.expire_all()
    return list(
        session.scalars(select(Event).where(Event.type == "flag_raised").order_by(Event.id))
    )


def flag_count(session: Session) -> int:
    session.expire_all()
    return session.execute(select(func.count()).select_from(CaseFlag)).scalar_one()


def assert_invalid(response: Response) -> None:
    assert response.status_code == 422, response.text
    assert isinstance(response.json()["detail"], list)


class TestFlagInput:
    def test_b1_flag_without_case_and_email_is_422(
        self, client: TestClient, session: Session
    ) -> None:
        assert_invalid(raise_flag(client))
        assert_invalid(
            client.post("/flags", json={"kind": "x", "severity": "soft", "created_by": "human"})
        )
        assert flag_count(session) == 0

    @pytest.mark.parametrize(
        "change",
        [
            {"kind": ""},
            {"kind": "x" * 51},
            {"severity": "medium"},
            {"created_by": "robot"},
            {"reason": "x" * 2001},
            {"case_id": "not-a-uuid"},
            {"unexpected": "field"},
        ],
    )
    def test_request_field_out_of_contract_is_422(
        self, client: TestClient, session: Session, change: dict[str, Any]
    ) -> None:
        case_id = add_case(session)
        assert_invalid(raise_flag(client, **{"case_id": case_id, **change}))
        assert flag_count(session) == 0

    def test_reason_defaults_to_empty(self, client: TestClient, session: Session) -> None:
        case_id = add_case(session)
        response = client.post(
            "/flags",
            json={"case_id": case_id, "kind": "x", "severity": "hard", "created_by": "human"},
        )
        assert response.status_code == 201, response.text
        assert response.json()["reason"] == ""
        assert response.json()["inbound_item_id"] is None

    def test_b2_unknown_case_is_404(self, client: TestClient, session: Session) -> None:
        response = raise_flag(client, case_id=str(uuid.uuid4()))
        assert response.status_code == 404
        assert response.json() == {"detail": "case not found"}
        assert flag_count(session) == 0
        assert flag_events(session) == []

    def test_b2_unknown_email_is_404(self, client: TestClient, session: Session) -> None:
        response = raise_flag(client, inbound_item_id=str(uuid.uuid4()))
        assert response.status_code == 404
        assert response.json() == {"detail": "inbound item not found"}
        assert flag_count(session) == 0

    def test_b2_known_case_with_unknown_email_is_404(
        self, client: TestClient, session: Session
    ) -> None:
        case_id = add_case(session)
        response = raise_flag(client, case_id=case_id, inbound_item_id=str(uuid.uuid4()))
        assert response.status_code == 404
        assert response.json() == {"detail": "inbound item not found"}
        assert flag_count(session) == 0

    @pytest.mark.parametrize("status", ["complete", "closed"])
    def test_b3_closed_case_can_be_flagged(
        self, client: TestClient, session: Session, status: str
    ) -> None:
        case_id = add_case(session, status=status)
        assert raise_flag(client, case_id=case_id).status_code == 201


class TestFlagCreated:
    def test_b4_b5_new_flag_is_201_with_every_field(
        self, client: TestClient, session: Session
    ) -> None:
        case_id = add_case(session)
        item_id = add_email(session)
        response = raise_flag(
            client, case_id=case_id, inbound_item_id=item_id, severity="hard", created_by="agent"
        )
        assert response.status_code == 201, response.text
        body = response.json()
        assert set(body) == {
            "id",
            "case_id",
            "inbound_item_id",
            "kind",
            "severity",
            "created_by",
            "reason",
            "created_at",
            "duplicate",
        }
        [stored] = all_flags(session)
        assert body["id"] == str(stored.id)
        assert body["case_id"] == case_id
        assert body["inbound_item_id"] == item_id
        assert body["kind"] == "missing_statement"
        assert body["severity"] == "hard"
        assert body["created_by"] == "agent"
        assert body["reason"] == "November statement missing"
        assert datetime.fromisoformat(body["created_at"]) == stored.created_at
        assert body["duplicate"] is False
        assert stored.resolved_at is None

    def test_b5_flag_on_an_email_only(self, client: TestClient, session: Session) -> None:
        item_id = add_email(session)
        response = raise_flag(client, inbound_item_id=item_id)
        assert response.status_code == 201, response.text
        assert response.json()["case_id"] is None
        [stored] = all_flags(session)
        assert stored.case_id is None
        assert str(stored.inbound_item_id) == item_id

    def test_b5_flag_raised_event(self, client: TestClient, session: Session) -> None:
        case_id = add_case(session)
        item_id = add_email(session)
        body = raise_flag(
            client, case_id=case_id, inbound_item_id=item_id, created_by="human"
        ).json()
        [event] = flag_events(session)
        assert str(event.case_id) == case_id
        assert event.payload["flag_id"] == body["id"]
        assert event.payload["inbound_item_id"] == item_id
        assert event.payload["kind"] == "missing_statement"
        assert event.payload["severity"] == "soft"
        assert event.payload["created_by"] == "human"

    def test_b5_flag_raised_event_without_case(self, client: TestClient, session: Session) -> None:
        item_id = add_email(session)
        body = raise_flag(client, inbound_item_id=item_id).json()
        [event] = flag_events(session)
        assert event.case_id is None
        assert event.payload["flag_id"] == body["id"]
        assert event.payload["inbound_item_id"] == item_id

    def test_b5_flag_raised_event_on_a_case_only(
        self, client: TestClient, session: Session
    ) -> None:
        case_id = add_case(session)
        raise_flag(client, case_id=case_id)
        [event] = flag_events(session)
        assert event.payload["inbound_item_id"] is None

    def test_b5_another_kind_is_another_flag(self, client: TestClient, session: Session) -> None:
        case_id = add_case(session)
        raise_flag(client, case_id=case_id, kind="missing_statement")
        response = raise_flag(client, case_id=case_id, kind="company_mismatch")
        assert response.status_code == 201
        assert flag_count(session) == 2
        assert len(flag_events(session)) == 2

    def test_b5_same_kind_on_another_subject_is_another_flag(
        self, client: TestClient, session: Session
    ) -> None:
        case_id = add_case(session)
        item_id = add_email(session)
        raise_flag(client, case_id=case_id)
        assert raise_flag(client, case_id=case_id, inbound_item_id=item_id).status_code == 201
        assert raise_flag(client, inbound_item_id=item_id).status_code == 201
        assert flag_count(session) == 3


class TestFlagRepeated:
    def test_b6_same_open_flag_is_200_duplicate_and_unchanged(
        self, client: TestClient, session: Session
    ) -> None:
        case_id = add_case(session)
        item_id = add_email(session)
        first = raise_flag(client, case_id=case_id, inbound_item_id=item_id).json()

        second = raise_flag(
            client,
            case_id=case_id,
            inbound_item_id=item_id,
            severity="hard",
            created_by="human",
            reason="changed reason",
        )

        assert second.status_code == 200, second.text
        assert second.json() == {**first, "duplicate": True}
        [stored] = all_flags(session)
        assert stored.severity == "soft"
        assert stored.reason == "November statement missing"
        assert len(flag_events(session)) == 1

    def test_b6_same_open_flag_on_a_case_only_is_a_duplicate(
        self, client: TestClient, session: Session
    ) -> None:
        """The open flag is matched on `(case_id, inbound_item_id, kind)` with an empty email."""
        case_id = add_case(session)
        first = raise_flag(client, case_id=case_id).json()
        second = raise_flag(client, case_id=case_id)
        assert second.status_code == 200, second.text
        assert second.json()["id"] == first["id"]
        assert flag_count(session) == 1

    def test_b6_same_open_flag_on_an_email_only_is_a_duplicate(
        self, client: TestClient, session: Session
    ) -> None:
        item_id = add_email(session)
        first = raise_flag(client, inbound_item_id=item_id).json()
        second = raise_flag(client, inbound_item_id=item_id)
        assert second.status_code == 200, second.text
        assert second.json()["id"] == first["id"]
        assert flag_count(session) == 1

    def test_b6_resolved_flag_does_not_count(self, client: TestClient, session: Session) -> None:
        case_id = add_case(session)
        first = raise_flag(client, case_id=case_id).json()
        stored = session.get(CaseFlag, uuid.UUID(first["id"]))
        assert stored is not None
        stored.resolved_at = datetime.now(UTC)
        stored.resolved_by = "reviewer@example.com"
        session.commit()

        second = raise_flag(client, case_id=case_id)

        assert second.status_code == 201, second.text
        assert second.json()["id"] != first["id"]
        assert second.json()["duplicate"] is False
        assert flag_count(session) == 2
        assert len(flag_events(session)) == 2
