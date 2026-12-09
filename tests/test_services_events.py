"""Implementer's own checks of `services.events.record_event`."""

import uuid

import pytest
from pydantic import BaseModel

from mca_intake.domain import (
    DecisionKind,
    DecisionPayload,
    EventType,
    FlagRaisedPayload,
    FlagSeverity,
    Role,
)
from mca_intake.services.events import event_type_for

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


class Stranger(BaseModel):
    note: str = ""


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
