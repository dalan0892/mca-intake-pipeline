"""Unit tests of request limits: times past the calendar in UTC and NUL in decision text."""

from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import pytest
from pydantic import ValidationError

from mca_intake.services.decisions import DecisionIn, FlagIn
from mca_intake.services.inbound import InboundIn

ITEM = "00000000-0000-4000-8000-0000000000a1"


def inbound(received_at: str | datetime) -> dict[str, Any]:
    return {"source": "folder", "external_id": "<a@x>", "sender": "", "received_at": received_at}


@pytest.mark.parametrize(
    "when",
    [
        "0001-01-01T00:00:00+14:00",
        "0001-01-01T00:59:59+01:00",
        "9999-12-31T23:00:00-05:00",
        "9999-12-31T23:59:59-00:01",
    ],
)
def test_received_at_past_the_calendar_in_utc_is_refused(when: str) -> None:
    with pytest.raises(ValidationError, match="years 1 to 9999 in UTC"):
        InboundIn.model_validate(inbound(when))


@pytest.mark.parametrize(
    "when",
    [
        datetime(1, 1, 1, tzinfo=UTC),
        datetime(9999, 12, 31, 23, 59, 59, tzinfo=UTC),
        datetime(9999, 12, 31, 20, tzinfo=timezone(timedelta(hours=-3))),
    ],
)
def test_received_at_within_the_calendar_in_utc_is_kept(when: datetime) -> None:
    assert InboundIn.model_validate(inbound(when)).received_at == when


@pytest.mark.parametrize(
    "body",
    [
        {"kind": "noise", "reason": "a\x00"},
        {"kind": "new_case", "company": "A\x00"},
        {"kind": "flag", "flag_kind": "k\x00", "classification": "reply"},
    ],
)
def test_nul_in_a_decision_text_is_refused(body: dict[str, Any]) -> None:
    with pytest.raises(ValidationError, match="NUL"):
        DecisionIn.model_validate(body)


@pytest.mark.parametrize("field", ["kind", "reason"])
def test_nul_in_a_flag_text_is_refused(field: str) -> None:
    body = {"inbound_item_id": ITEM, "kind": "k", "severity": "soft", "reason": "r"}
    body[field] = "x\x00"

    with pytest.raises(ValidationError, match="NUL"):
        FlagIn.model_validate(body)


def test_text_without_nul_is_accepted() -> None:
    decision = DecisionIn.model_validate({"kind": "new_case", "company": "Acme", "reason": "r"})
    flag = FlagIn.model_validate({"inbound_item_id": ITEM, "kind": "k", "severity": "soft"})

    assert (decision.company, flag.kind) == ("Acme", "k")
