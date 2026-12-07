"""Implementer's own checks of the events decisions write; the acceptance tests live elsewhere."""

from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

import factories
from factories import new_message_id
from mca_intake.db.models import Event
from mca_intake.domain import EVENT_PAYLOADS, EventType


def post_email(client: TestClient) -> str:
    message_id = new_message_id("ev")
    return factories.post_email(
        client, external_id=message_id, message_id=message_id, sender="mike@broker.example"
    )


def flag_decision(client: TestClient, item_id: str) -> int:
    response = client.post(
        f"/inbound/{item_id}/decision",
        json={
            "kind": "flag",
            "decided_by": "agent",
            "flag_kind": "other_company",
            "classification": "reply",
        },
    )
    code: int = response.status_code
    return code


def raise_flag(client: TestClient, item_id: str, severity: str) -> None:
    response = client.post(
        "/flags",
        json={
            "inbound_item_id": item_id,
            "kind": "other_company",
            "severity": severity,
            "created_by": "human",
        },
    )
    assert response.status_code == 201


def flag_events(session: Session) -> list[dict[str, Any]]:
    return list(
        session.scalars(select(Event.payload).where(Event.type == "flag_raised").order_by(Event.id))
    )


@pytest.mark.db
@pytest.mark.parametrize(("before", "expected"), [(None, None), ("soft", "soft"), ("hard", "hard")])
def test_flag_decision_records_the_severity_it_found(
    client: TestClient, session: Session, before: str | None, expected: str | None
) -> None:
    item_id = post_email(client)
    if before is not None:
        raise_flag(client, item_id, before)

    assert flag_decision(client, item_id) == 201
    assert flag_decision(client, item_id) == 200

    events = flag_events(session)
    assert len(events) == (1 if before is None else 2)
    assert events[-1]["severity_before"] == expected


@pytest.mark.db
def test_every_written_event_fits_its_payload_model(client: TestClient, session: Session) -> None:
    first = post_email(client)
    created = client.post(
        f"/inbound/{first}/decision",
        json={"kind": "new_case", "decided_by": "human", "company": "Deli Corp"},
    ).json()
    reply = post_email(client)
    client.post(
        f"/inbound/{reply}/decision",
        json={"kind": "link", "decided_by": "human", "case_id": created["case_id"]},
    )
    noise = post_email(client)
    client.post(f"/inbound/{noise}/decision", json={"kind": "noise", "decided_by": "filter"})
    flagged = post_email(client)
    raise_flag(client, flagged, "soft")
    flag_decision(client, flagged)

    events = session.execute(select(Event.type, Event.payload).order_by(Event.id)).all()

    assert {event_type for event_type, _ in events} == set(EventType)
    for event_type, payload in events:
        EVENT_PAYLOADS[EventType(event_type)].model_validate(payload)
