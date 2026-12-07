"""Properties of `POST /inbound` and `GET /inbound/{id}` on the real database.

Any body the contract (`InboundIn`) accepts is stored and read back as sent; a repeat is a
duplicate with the same id and writes nothing; no body ever gives a server error.
"""

from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from sqlalchemy import Engine, func, select

from mca_intake.api.inbound import InboundIn
from mca_intake.db.models import Event, InboundAttachment, InboundItemRecord
from properties.api import api_on_rollback

pytestmark = pytest.mark.db

_TEXT = st.text(alphabet=st.characters(codec="utf-8", exclude_categories=["Cs"]), max_size=40)
_CLEAN = _TEXT.map(lambda s: s.replace("\x00", ""))
_ID_CHARS = st.characters(min_codepoint=0x21, max_codepoint=0x7E, exclude_characters="<>")
_MESSAGE_ID = st.text(alphabet=_ID_CHARS, min_size=1, max_size=30).map(lambda s: f"<{s}>")
_OFFSETS = st.integers(-14 * 60, 14 * 60).map(lambda m: timezone(timedelta(minutes=m)))
_WHEN = st.datetimes(
    min_value=datetime(1, 1, 2),  # naive bounds; the zone comes from _OFFSETS
    max_value=datetime(9999, 12, 30),  # same
    timezones=_OFFSETS,
)
_SHA = st.binary(min_size=32, max_size=32).map(bytes.hex)


@st.composite
def inbound_body(draw: st.DrawFn) -> dict[str, Any]:
    """A `POST /inbound` body inside the contract, with unicode, odd ids and far dates."""
    message_id = draw(st.none() | _MESSAGE_ID)
    references = draw(st.lists(_MESSAGE_ID, max_size=3, unique=True))
    external_id = message_id or "sha256:" + draw(_SHA)
    attachment = st.fixed_dictionaries(
        {
            "filename": _CLEAN.filter(bool),
            "content_type": st.sampled_from(["application/pdf", "image/png", "x/y"]),
            "size": st.integers(0, 2**63 - 1),
            "sha256": _SHA,
        }
    )
    return {
        "source": draw(st.sampled_from(["folder", "gmail"])),
        "external_id": external_id,
        "message_id": message_id,
        "in_reply_to": draw(st.none() | _MESSAGE_ID),
        "references": references,
        "thread_key": references[0] if references else external_id,
        "sender": draw(_CLEAN),
        "subject": draw(_CLEAN),
        "body": draw(_CLEAN),
        "received_at": draw(_WHEN).isoformat(),
        "headers": draw(st.lists(st.tuples(_CLEAN.filter(bool), _CLEAN), max_size=5)),
        "attachments": draw(st.lists(attachment, max_size=3)),
    }


def same_instant(sent: str, stored: str) -> bool:
    return datetime.fromisoformat(sent) == datetime.fromisoformat(stored)


@settings(max_examples=60)
@given(inbound_body())
def test_stored_email_reads_back_as_sent_and_a_repeat_is_a_duplicate(
    migrated_engine: Engine, body: dict[str, Any]
) -> None:
    InboundIn.model_validate(body)  # the generator stays inside the contract
    with api_on_rollback(migrated_engine) as (session, client):
        created = client.post("/inbound", json=body)
        assert created.status_code == 201, created.text
        item_id = created.json()["id"]
        rows = session.scalar(select(func.count()).select_from(InboundItemRecord))
        events = session.scalar(select(func.count()).select_from(Event))
        files = session.scalar(select(func.count()).select_from(InboundAttachment))
        repeat = client.post("/inbound", json=body)
        assert repeat.status_code == 200, repeat.text
        assert repeat.json() == {"id": item_id, "duplicate": True}
        assert session.scalar(select(func.count()).select_from(InboundItemRecord)) == rows
        assert session.scalar(select(func.count()).select_from(Event)) == events
        assert session.scalar(select(func.count()).select_from(InboundAttachment)) == files
        read = client.get(f"/inbound/{item_id}")
        assert read.status_code == 200, read.text
        stored = read.json()
    for field in ("source", "external_id", "message_id", "in_reply_to", "references"):
        assert stored[field] == body[field], field
    for field in ("thread_key", "sender", "subject", "body"):
        assert stored[field] == body[field], field
    assert stored["headers"] == [list(pair) for pair in body["headers"]]
    assert stored["attachments"] == body["attachments"]
    assert same_instant(body["received_at"], stored["received_at"])
    assert stored["classification"] is None


@settings(max_examples=40)
@given(inbound_body(), st.sampled_from(["sender", "subject", "body", "headers", "filename"]))
def test_a_nul_character_is_refused_with_422_and_writes_nothing(
    migrated_engine: Engine, body: dict[str, Any], field: str
) -> None:
    if field == "headers":
        body["headers"] = [*body["headers"], ["X-Nul", "a\x00b"]]
    elif field == "filename":
        body["attachments"] = [
            {"filename": "a\x00.pdf", "content_type": "x/y", "size": 1, "sha256": "0" * 64}
        ]
    else:
        body[field] = body[field] + "\x00"
    with api_on_rollback(migrated_engine) as (session, client):
        response = client.post("/inbound", json=body)
        assert response.status_code == 422, response.text
        assert session.scalar(select(func.count()).select_from(InboundItemRecord)) == 0


FIX_FAR_DATE = (
    "bug found by P.7: received_at outside years 1..9999 in UTC is stored, then reading it "
    "gives 500; fix with P.5b"
)


@pytest.mark.xfail(strict=True, raises=AssertionError, reason=FIX_FAR_DATE)
@pytest.mark.parametrize("when", ["0001-01-01T00:00:00+14:00", "9999-12-31T23:00:00-05:00"])
def test_received_at_past_the_calendar_in_utc_is_refused_or_reads_back(
    migrated_engine: Engine, when: str
) -> None:
    body = {"source": "folder", "external_id": "<far@x.example>", "sender": "", "received_at": when}
    with api_on_rollback(migrated_engine) as (_, client):
        created = client.post("/inbound", json=body)
        if created.status_code == 422:
            return
        assert created.status_code == 201, created.text
        one = client.get(f"/inbound/{created.json()['id']}")
        new = client.get("/inbound/new")
    assert (one.status_code, new.status_code) == (200, 200)
