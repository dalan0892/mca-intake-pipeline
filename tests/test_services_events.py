"""Implementer's own checks of `services.events.record_event`."""

import uuid

import pytest
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from mca_intake.db.models import Event
from mca_intake.domain import (
    CaseCreatedPayload,
    DecisionKind,
    DecisionPayload,
    EventType,
    FlagDecisionPayload,
    FlagRaisedEventPayload,
    FlagRaisedPayload,
    FlagSeverity,
    InboundReceivedPayload,
    Role,
)
from mca_intake.services.events import EVENT_TYPES_BY_PAYLOAD, event_type_for, record_event

ITEM = uuid.uuid4()


def decision_payload() -> DecisionPayload:
    return DecisionPayload(
        inbound_item_id=ITEM,
        decision=DecisionKind.NOISE,
        decided_by=Role.AGENT,
        confidence=None,
        reason="",
    )


def flag_payload() -> FlagRaisedPayload:
    return FlagRaisedPayload(
        flag_id=uuid.uuid4(),
        inbound_item_id=ITEM,
        kind="company_mismatch",
        severity=FlagSeverity.SOFT,
        created_by=Role.HUMAN,
    )


def flag_decision_payload() -> FlagDecisionPayload:
    return FlagDecisionPayload(
        **decision_payload().model_dump(),
        flag_id=uuid.uuid4(),
        kind="company_mismatch",
        severity_before=None,
    )


class Stranger(BaseModel):
    note: str = ""


def test_each_payload_class_maps_to_its_event_types() -> None:
    assert EVENT_TYPES_BY_PAYLOAD[InboundReceivedPayload] == {EventType.INBOUND_RECEIVED}
    assert EVENT_TYPES_BY_PAYLOAD[CaseCreatedPayload] == {EventType.CASE_CREATED}
    assert EVENT_TYPES_BY_PAYLOAD[DecisionPayload] == {
        EventType.CASE_LINKED,
        EventType.NOISE_RECEIVED,
    }
    for flag_class in (FlagRaisedEventPayload, FlagRaisedPayload, FlagDecisionPayload):
        assert EVENT_TYPES_BY_PAYLOAD[flag_class] == {EventType.FLAG_RAISED}


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        (InboundReceivedPayload(inbound_item_id=ITEM, source="folder"), EventType.INBOUND_RECEIVED),
        (flag_payload(), EventType.FLAG_RAISED),
        (flag_decision_payload(), EventType.FLAG_RAISED),
        (FlagRaisedEventPayload(flag_payload()), EventType.FLAG_RAISED),
    ],
)
def test_a_payload_of_one_type_needs_no_event_type(payload: BaseModel, expected: EventType) -> None:
    assert event_type_for(payload) == expected
    assert event_type_for(payload, expected) == expected


def test_a_shared_payload_takes_the_named_type() -> None:
    assert event_type_for(decision_payload(), EventType.NOISE_RECEIVED) == EventType.NOISE_RECEIVED
    assert event_type_for(decision_payload(), EventType.CASE_LINKED) == EventType.CASE_LINKED


@pytest.mark.parametrize(
    ("payload", "event_type", "message"),
    [
        (decision_payload(), None, "event_type is required"),
        (decision_payload(), EventType.CASE_CREATED, "does not take a DecisionPayload"),
        (flag_payload(), EventType.CASE_LINKED, "does not take a FlagRaisedPayload"),
        (Stranger(), None, "Stranger is not an event payload"),
    ],
)
def test_a_payload_that_does_not_fit_is_a_value_error(
    payload: BaseModel, event_type: EventType | None, message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        event_type_for(payload, event_type)


@pytest.mark.db
def test_record_event_writes_the_derived_type_and_the_json_payload(session: Session) -> None:
    payload = flag_payload()
    record_event(session, None, payload)
    session.flush()
    stored = session.scalars(select(Event).order_by(Event.created_at.desc())).first()
    assert stored is not None
    assert stored.type == EventType.FLAG_RAISED
    assert stored.case_id is None
    assert stored.payload == payload.model_dump(mode="json")


@pytest.mark.db
def test_record_event_with_a_wrong_type_adds_nothing(session: Session) -> None:
    before = session.scalar(select(func.count()).select_from(Event))
    with pytest.raises(ValueError, match="does not take"):
        record_event(session, None, decision_payload(), event_type=EventType.FLAG_RAISED)
    session.flush()
    assert session.scalar(select(func.count()).select_from(Event)) == before
