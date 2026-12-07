"""Properties of decisions: an accepted `DecisionIn` fits the database, and
`POST /inbound/{id}/decision` never answers with a server error.
"""

import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from hypothesis import event, given, settings
from hypothesis import strategies as st
from pydantic import ValidationError
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from factories import bearer
from mca_intake.api.decisions import DecisionIn, decision_input_problems
from mca_intake.db.models import (
    DECISION_KINDS,
    FLAG_AUTHORS,
    Case,
    CaseFlag,
    Event,
    InboundItemRecord,
)
from mca_intake.domain import Role
from properties.api import api_on_rollback

# NUL is left out: a NUL in a decision or a flag is a known 500 with its own tests below,
# and would hide every other failure here.
_TEXT = st.text(
    alphabet=st.characters(codec="utf-8", exclude_categories=["Cs"], exclude_characters="\x00"),
    max_size=20,
)
FIX_NUL = "bug found by P.7: a NUL in a decision or a flag gives 500, not 422; fix in P.5c"


def _field(values: st.SearchStrategy[Any]) -> st.SearchStrategy[Any]:
    """A field value, sometimes left out of the body (`...`)."""
    return st.one_of(st.just(...), st.none(), values)


def _ids(case_ids: tuple[str, ...]) -> st.SearchStrategy[str]:
    unknown = st.uuids().map(str)
    return st.sampled_from(case_ids) | unknown if case_ids else unknown


# The roles whose key may record a decision of each kind; any other kind is refused by the
# body's validation, so every role may send it.
DECIDERS = {"noise": FLAG_AUTHORS}
DEFAULT_DECIDERS = ("agent", "human")


@st.composite
def _fitting_decision(draw: st.DrawFn, case_ids: tuple[str, ...]) -> dict[str, Any]:
    """A decision whose fields fit its kind; `decided_by` names the role whose key sends it."""
    kind = draw(st.sampled_from(DECISION_KINDS))
    body: dict[str, Any] = {
        "kind": kind,
        "decided_by": draw(st.sampled_from(DECIDERS.get(kind, DEFAULT_DECIDERS))),
        "reason": draw(_TEXT),
        "confidence": draw(st.none() | st.sampled_from([0.8, 0.9, 1.0])),
    }
    if body["decided_by"] == "agent" and kind in ("link", "new_case"):
        body["confidence"] = draw(st.sampled_from([0.8, 0.95, 1.0]))
    if kind in ("link", "noise", "flag"):
        body["case_id"] = draw(_ids(case_ids) if kind == "link" else st.none() | _ids(case_ids))
    if kind == "new_case":
        body["company"] = draw(_TEXT.filter(bool))
        body["previous_case_id"] = draw(st.none() | _ids(case_ids))
    if kind == "flag":
        body["flag_kind"] = draw(_TEXT.filter(bool))
        body["classification"] = draw(st.sampled_from(["new_application", "reply"]))
    return body


@st.composite
def decision_body(draw: st.DrawFn, case_ids: tuple[str, ...] = ()) -> tuple[Role, dict[str, Any]]:
    """The role whose key sends a decision, and its body: mostly one that fits its kind,
    sometimes with one field broken. An author named in the body is a broken field.
    """
    body = draw(_fitting_decision(case_ids))
    role = Role(body.pop("decided_by"))
    if draw(st.integers(0, 2)) > 0:
        return role, body
    broken = {
        "kind": st.sampled_from([*DECISION_KINDS, "merge", ""]),
        "decided_by": st.sampled_from([*FLAG_AUTHORS, "robot"]),
        "reason": _TEXT,
        "confidence": st.sampled_from([0.0, 0.5, 0.79, 1.5, -0.1]),
        "case_id": _ids(case_ids),
        "company": _TEXT,
        "previous_case_id": _ids(case_ids),
        "classification": st.sampled_from(["new_application", "reply", "other"]),
        "flag_kind": _TEXT,
    }
    name = draw(st.sampled_from(sorted(broken)))
    value = draw(_field(broken[name]))
    if value is ...:
        body.pop(name, None)
    else:
        body[name] = value
    if body.get("kind") != "noise" and role == Role.FILTER:
        role = Role.HUMAN  # the filter's key may only record noise
    return role, body


@given(decision_body())
def test_an_accepted_decision_fits_the_database_checks(drawn: tuple[Role, dict[str, Any]]) -> None:
    _, body = drawn
    try:
        decision = DecisionIn.model_validate(body)
    except ValidationError:
        return
    assert "decided_by" not in body
    assert decision_input_problems(decision) == []
    assert decision.kind in DECISION_KINDS
    assert len(decision.reason) <= 2000
    if decision.kind == "flag":
        assert decision.flag_kind
        assert decision.classification is not None


def counts(session: Session) -> tuple[int, ...]:
    tables = (Case, CaseFlag, Event)
    return tuple(session.scalar(select(func.count()).select_from(t)) or 0 for t in tables)


def stored_email(session: Session, item_id: uuid.UUID | None = None) -> uuid.UUID:
    own_id = f"<{uuid.uuid4()}@x.example>"
    record = InboundItemRecord(
        id=item_id or uuid.uuid4(),
        source="folder",
        external_id=own_id,
        message_id=own_id,
        thread_key=own_id,
        sender="broker@x.example",
        received_at=datetime(2026, 12, 1, tzinfo=UTC),
    )
    session.add(record)
    session.flush()
    return record.id


OPEN_CASE = "00000000-0000-4000-8000-000000000001"
CLOSED_CASE = "00000000-0000-4000-8000-000000000002"


@pytest.mark.db
@settings(max_examples=80)
@given(decision_body(case_ids=(OPEN_CASE, CLOSED_CASE)))
def test_a_decision_never_gives_a_server_error_and_a_refusal_writes_nothing(
    migrated_engine: Engine, drawn: tuple[Role, dict[str, Any]]
) -> None:
    role, body = drawn
    with api_on_rollback(migrated_engine, role) as (session, client):
        session.add(Case(id=uuid.UUID(OPEN_CASE), source="folder", status="in_progress"))
        session.add(Case(id=uuid.UUID(CLOSED_CASE), source="folder", status="closed"))
        item_id = stored_email(session)
        session.commit()  # a refused request rolls its session back: keep the seed apart
        before = counts(session)
        response = client.post(f"/inbound/{item_id}/decision", json=body)
        event(f"status {response.status_code}")
        assert response.status_code in (200, 201, 404, 409, 422), response.text
        if response.status_code >= 400:
            assert counts(session) == before
            stored = session.get(InboundItemRecord, item_id)
            assert stored is not None
            assert stored.decision is None
            return
        after = counts(session)
        repeat = client.post(f"/inbound/{item_id}/decision", json=body)
        assert repeat.status_code == 200, repeat.text
        assert repeat.json()["duplicate"] is True
        assert counts(session) == after


@st.composite
def flag_body(
    draw: st.DrawFn, item_id: str, case_ids: tuple[str, ...]
) -> tuple[Role, dict[str, Any]]:
    """The role whose key raises a flag, and a `POST /flags` body: mostly valid, sometimes with
    one field broken or left out. An author named in the body is a broken field.
    """
    subject = draw(st.sampled_from(["case", "email", "both"]))
    role = draw(st.sampled_from([Role.AGENT, Role.HUMAN]))
    body: dict[str, Any] = {
        "kind": draw(_TEXT.filter(bool)),
        "severity": draw(st.sampled_from(["soft", "hard"])),
        "reason": draw(_TEXT),
    }
    if subject in ("case", "both"):
        body["case_id"] = draw(_ids(case_ids))
    if subject in ("email", "both"):
        body["inbound_item_id"] = draw(st.sampled_from([item_id, str(uuid.uuid4())]))
    if draw(st.integers(0, 2)) > 0:
        return role, body
    broken = {
        "kind": _TEXT,
        "severity": st.sampled_from(["soft", "hard", "loud"]),
        "created_by": st.sampled_from([*FLAG_AUTHORS, "robot"]),
        "case_id": _ids(case_ids),
        "inbound_item_id": st.uuids().map(str),
    }
    name = draw(st.sampled_from(sorted(broken)))
    value = draw(_field(broken[name]))
    if value is ...:
        body.pop(name, None)
    else:
        body[name] = value
    return role, body


ITEM = "00000000-0000-4000-8000-0000000000a1"


@pytest.mark.db
@settings(max_examples=60)
@given(flag_body(ITEM, (OPEN_CASE, CLOSED_CASE)))
def test_a_flag_never_gives_a_server_error_and_a_refusal_writes_nothing(
    migrated_engine: Engine, drawn: tuple[Role, dict[str, Any]]
) -> None:
    role, body = drawn
    with api_on_rollback(migrated_engine, role) as (session, client):
        session.add(Case(id=uuid.UUID(OPEN_CASE), source="folder", status="in_progress"))
        session.add(Case(id=uuid.UUID(CLOSED_CASE), source="folder", status="closed"))
        stored_email(session, uuid.UUID(ITEM))
        session.commit()  # a refused request rolls its session back: keep the seed apart
        before = counts(session)
        response = client.post("/flags", json=body)
        event(f"status {response.status_code}")
        assert response.status_code in (200, 201, 404, 422), response.text
        if response.status_code >= 400:
            assert counts(session) == before
            return
        after = counts(session)
        repeat = client.post("/flags", json=body)
        assert repeat.status_code == 200, repeat.text
        assert repeat.json()["duplicate"] is True
        assert counts(session) == after


NUL_BODIES = {
    "noise_reason": ("decision", Role.FILTER, {"kind": "noise", "reason": "a\x00"}),
    "new_case_company": ("decision", Role.HUMAN, {"kind": "new_case", "company": "A\x00"}),
    "flag_kind": (
        "decision",
        Role.HUMAN,
        {"kind": "flag", "flag_kind": "k\x00", "classification": "reply"},
    ),
    "flags_reason": (
        "flags",
        Role.HUMAN,
        {"inbound_item_id": ITEM, "kind": "k", "severity": "soft", "reason": "r\x00"},
    ),
}


@pytest.mark.db
@pytest.mark.xfail(strict=True, raises=AssertionError, reason=FIX_NUL)
@pytest.mark.parametrize(("route", "role", "body"), NUL_BODIES.values(), ids=NUL_BODIES.keys())
def test_a_nul_character_in_a_decision_or_flag_is_refused_with_422(
    migrated_engine: Engine, route: str, role: Role, body: dict[str, Any]
) -> None:
    with api_on_rollback(migrated_engine) as (session, client):
        stored_email(session, uuid.UUID(ITEM))
        path = "/flags" if route == "flags" else f"/inbound/{ITEM}/decision"
        response = client.post(path, json=body, headers=bearer(role))
    assert response.status_code == 422, response.text
