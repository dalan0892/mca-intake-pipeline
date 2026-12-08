"""Implementer's own checks of the domain dictionary; the acceptance tests live elsewhere."""

import uuid

import pytest
from pydantic import ValidationError

from mca_intake.domain import (
    EVENT_PAYLOADS,
    EventType,
)

ITEM = str(uuid.uuid4())
DECISION = {
    "inbound_item_id": ITEM,
    "decision": "noise",
    "decided_by": "filter",
    "confidence": None,
    "reason": "Auto-Submitted: auto-replied",
}


def test_decision_payload_refuses_an_extra_field() -> None:
    model = EVENT_PAYLOADS[EventType.NOISE_RECEIVED]
    assert model.model_validate(DECISION).model_dump(mode="json") == DECISION
    with pytest.raises(ValidationError):
        model.model_validate({**DECISION, "previous_case_id": None})


@pytest.mark.parametrize("severity_before", [None, "soft", "hard"])
def test_flag_raised_takes_a_flag_decision(severity_before: str | None) -> None:
    payload = {
        **DECISION,
        "decision": "flag",
        "flag_id": str(uuid.uuid4()),
        "kind": "other_company",
        "severity_before": severity_before,
    }
    model = EVENT_PAYLOADS[EventType.FLAG_RAISED]
    assert model.model_validate(payload).model_dump(mode="json") == payload


def test_flag_raised_takes_a_standalone_flag() -> None:
    payload = {
        "flag_id": str(uuid.uuid4()),
        "inbound_item_id": None,
        "kind": "missing_statement",
        "severity": "soft",
        "created_by": "human",
    }
    model = EVENT_PAYLOADS[EventType.FLAG_RAISED]
    assert model.model_validate(payload).model_dump(mode="json") == payload


def test_flag_raised_refuses_a_mix_of_both_shapes() -> None:
    payload = {
        **DECISION,
        "decision": "flag",
        "flag_id": str(uuid.uuid4()),
        "kind": "other_company",
        "severity_before": None,
        "severity": "hard",
    }
    with pytest.raises(ValidationError):
        EVENT_PAYLOADS[EventType.FLAG_RAISED].model_validate(payload)
