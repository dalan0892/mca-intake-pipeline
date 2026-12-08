"""Acceptance tests: API keys per role (`Authorization: Bearer <key>`).

Each test names the rule of the step's contract it checks (1-11, 13) in its name. The API reads
its settings through `Depends(get_settings)`; the tests override it with known keys
(`factories.API_KEYS`) or with settings built here. Rule 12 is the rest of the suite.
"""

import hashlib
import hmac
import importlib
import logging
import os
import re
import shutil
import subprocess
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

import factories
from factories import API_KEYS, FIXTURES, ListSource, bearer, seed_case, seed_email
from mca_intake.adapters.folder import parse_eml
from mca_intake.adapters.intake_api import IntakeApiClient, IntakeApiError
from mca_intake.config import Settings, get_settings
from mca_intake.core.filter import run_filter
from mca_intake.db.models import (
    Case,
    CaseFlag,
    CaseThread,
    Document,
    Event,
    InboundAttachment,
    InboundItemRecord,
    Outbox,
)
from mca_intake.db.session import get_engine
from mca_intake.domain import Role

ROOT = Path(__file__).resolve().parents[2]
INVALID = {"detail": "missing or invalid API key"}
COMPANY = "Marbleton Deli Corp"
UNKNOWN_KEY = "an-unknown-key-that-no-role-has-0123456789"
VALID_LENGTH_KEY = "k" * 32


# --- the calls of the API ------------------------------------------------------------------


@dataclass(frozen=True)
class Ids:
    """A stored email without a decision and an open case, for the paths and bodies."""

    item: str
    case: str


@dataclass(frozen=True)
class Call:
    """One route of the API with a valid request; `{item}` and `{case}` are filled in."""

    name: str
    method: str
    path: str
    body: Callable[[Ids], dict[str, Any]] | None
    ok: int


def _decision(kind: str) -> Callable[[Ids], dict[str, Any]]:
    bodies: dict[str, Callable[[Ids], dict[str, Any]]] = {
        "noise": lambda ids: {"kind": "noise", "reason": "auto-reply"},
        "link": lambda ids: {"kind": "link", "case_id": ids.case, "confidence": 0.9},
        "new_case": lambda ids: {"kind": "new_case", "company": "Acme LLC", "confidence": 0.9},
        "flag": lambda ids: {
            "kind": "flag",
            "case_id": ids.case,
            "flag_kind": "company_mismatch",
            "classification": "reply",
        },
    }
    return bodies[kind]


def _flag(ids: Ids) -> dict[str, Any]:
    return {
        "case_id": ids.case,
        "inbound_item_id": ids.item,
        "kind": "missing_statement",
        "severity": "soft",
    }


CALLS = {
    call.name: call
    for call in [
        Call("store", "POST", "/inbound", lambda ids: factories.email(), 201),
        Call("list_new", "GET", "/inbound/new", None, 200),
        Call("get_email", "GET", "/inbound/{item}", None, 200),
        Call("candidates", "GET", "/inbound/{item}/candidates", None, 200),
        Call("find_cases", "GET", f"/cases?company={COMPANY}", None, 200),
        Call("get_case", "GET", "/cases/{case}", None, 200),
        Call("noise", "POST", "/inbound/{item}/decision", _decision("noise"), 201),
        Call("link", "POST", "/inbound/{item}/decision", _decision("link"), 201),
        Call("new_case", "POST", "/inbound/{item}/decision", _decision("new_case"), 201),
        Call("flag", "POST", "/inbound/{item}/decision", _decision("flag"), 201),
        Call("raise_flag", "POST", "/flags", _flag, 201),
    ]
}

# The matrix of rights: the 403 text of each refused cell, None where the role may call.
FORBIDDEN: dict[tuple[str, Role], str] = {
    ("store", Role.AGENT): "role agent may not store emails",
    ("link", Role.FILTER): "role filter may not record a link decision",
    ("new_case", Role.FILTER): "role filter may not record a new_case decision",
    ("flag", Role.FILTER): "role filter may not record a flag decision",
    ("raise_flag", Role.FILTER): "role filter may not raise flags",
}
CELLS = [(name, role) for name in CALLS for role in Role]


def seed_ids(session: Session) -> Ids:
    case_id = seed_case(session, company_name=COMPANY, thread_key=factories.new_message_id())
    return Ids(item=str(seed_email(session)), case=str(case_id))


def send(
    client: TestClient, call: Call, ids: Ids, headers: dict[str, str] | None = None
) -> httpx.Response:
    path = call.path.format(item=ids.item, case=ids.case)
    body = call.body(ids) if call.body is not None else None
    return client.request(call.method, path, json=body, headers=headers)


def counts(session: Session) -> dict[str, int]:
    """Rows of every table a call may write; equal before and after means nothing was written."""
    session.expire_all()
    tables = (
        InboundItemRecord,
        InboundAttachment,
        Case,
        CaseThread,
        CaseFlag,
        Document,
        Event,
        Outbox,
    )
    return {
        t.__tablename__: session.execute(select(func.count()).select_from(t)).scalar_one()
        for t in tables
    }


def decision_of(session: Session, item_id: str) -> str | None:
    session.expire_all()
    record = session.get(InboundItemRecord, uuid.UUID(item_id))
    assert record is not None
    return record.decision


def events_of(session: Session, item_id: str) -> list[Event]:
    session.expire_all()
    return list(
        session.scalars(
            select(Event)
            .where(Event.payload["inbound_item_id"].astext == item_id)
            .where(Event.type != "inbound_received")
            .order_by(Event.id)
        )
    )


def keys_settings(**keys: str | None) -> Settings:
    """Settings with only the given role keys (`filter`, `agent`, `human`); nothing from `.env`."""
    fields = {f"api_key_{role}": value for role, value in keys.items()}
    return Settings(_env_file=None, **fields)  # type: ignore[arg-type] # keys are str here


@pytest.fixture(autouse=True)
def _no_exported_role_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    """Role keys exported in the shell never reach the settings built here; tests set their own."""
    for role in Role:
        monkeypatch.delenv(f"API_KEY_{role.value.upper()}", raising=False)


@pytest.fixture
def raw(api_app: FastAPI) -> TestClient:
    """A client of the API with the known keys that sends no `Authorization` header itself."""
    return TestClient(api_app)


@pytest.fixture
def ids(session: Session) -> Ids:
    return seed_ids(session)


# --- rule 1: a missing or invalid key is 401 on every route but /health --------------------

BAD_AUTHORIZATION = {
    "missing": None,
    "basic_scheme": "Basic dXNlcjpwYXNzd29yZA==",
    "basic_with_a_valid_key": f"Basic {API_KEYS[Role.HUMAN]}",
    "empty_bearer": "Bearer ",
    "bare_scheme": "Bearer",
    "unknown_key": f"Bearer {UNKNOWN_KEY}",
    "key_with_a_suffix": f"Bearer {API_KEYS[Role.HUMAN]}x",
    "key_cut_short": f"Bearer {API_KEYS[Role.HUMAN][:-1]}",
    "key_alone_without_scheme": API_KEYS[Role.HUMAN],
    "header_over_1000_characters": "Bearer " + "a" * 1000,
}


def assert_unauthorized(response: httpx.Response) -> None:
    assert response.status_code == 401, response.text
    assert response.json() == INVALID
    assert response.headers.get("WWW-Authenticate") == "Bearer"


# The header is read the same way on every route: a missing key is tried on every route, every
# other bad header on one read and one write route.
RULE1_CASES = [(call_name, "missing") for call_name in CALLS] + [
    (call_name, variant)
    for call_name in ("get_case", "new_case")
    for variant in BAD_AUTHORIZATION
    if variant != "missing"
]


@pytest.mark.db
@pytest.mark.parametrize(
    ("call_name", "variant"), RULE1_CASES, ids=[f"{c}-{v}" for c, v in RULE1_CASES]
)
def test_rule1_missing_or_invalid_key_is_401_and_writes_nothing(
    raw: TestClient, session: Session, ids: Ids, call_name: str, variant: str
) -> None:
    value = BAD_AUTHORIZATION[variant]
    headers = None if value is None else {"Authorization": value}
    before = counts(session)

    response = send(raw, CALLS[call_name], ids, headers)

    assert_unauthorized(response)
    assert counts(session) == before


@pytest.mark.db
@pytest.mark.parametrize("call_name", ["get_email", "get_case", "noise", "raise_flag"])
def test_rule1_401_comes_before_an_unknown_id(raw: TestClient, call_name: str) -> None:
    unknown = Ids(item=str(uuid.uuid4()), case=str(uuid.uuid4()))
    assert_unauthorized(send(raw, CALLS[call_name], unknown, {"Authorization": "Bearer x"}))


@pytest.mark.db
def test_rule1_a_valid_key_of_another_settings_is_refused(api_app: FastAPI, ids: Ids) -> None:
    """The key is checked against the settings the API reads, not against any fixed value."""
    other = "z" * 40
    api_app.dependency_overrides[get_settings] = lambda: keys_settings(human=other)
    client = TestClient(api_app)
    assert_unauthorized(send(client, CALLS["get_case"], ids, bearer(Role.HUMAN)))
    response = send(client, CALLS["get_case"], ids, {"Authorization": f"Bearer {other}"})
    assert response.status_code == 200, response.text


# --- rule 2: /health needs no key ----------------------------------------------------------


@pytest.mark.db
@pytest.mark.parametrize("settings", ["known_keys", "no_keys"])
def test_rule2_health_answers_without_a_key(
    api_app: FastAPI, migrated_engine: Engine, settings: str
) -> None:
    api_app.dependency_overrides[get_engine] = lambda: migrated_engine
    if settings == "no_keys":
        no_keys = keys_settings()
        api_app.dependency_overrides[get_settings] = lambda: no_keys
    client = TestClient(api_app)

    response = client.get("/health")
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "ok"
    assert client.get("/health", headers={"Authorization": "Bearer nope"}).status_code == 200


# --- rule 3: a role without a key in the settings cannot call ------------------------------


@pytest.mark.db
@pytest.mark.parametrize("missing", list(Role))
@pytest.mark.parametrize("unset", [None, ""])
def test_rule3_key_of_a_role_missing_from_settings_is_refused(
    api_app: FastAPI, ids: Ids, missing: Role, unset: str | None
) -> None:
    keys: dict[str, str | None] = {role.value: API_KEYS[role] for role in Role}
    keys[missing.value] = unset
    api_app.dependency_overrides[get_settings] = lambda: keys_settings(**keys)
    client = TestClient(api_app)

    assert_unauthorized(send(client, CALLS["get_case"], ids, bearer(missing)))
    for role in Role:
        if role != missing:
            response = send(client, CALLS["get_case"], ids, bearer(role))
            assert response.status_code == 200, (role, response.text)


@pytest.mark.db
@pytest.mark.parametrize("call_name", list(CALLS))
def test_rule3_without_any_key_every_route_is_401(
    api_app: FastAPI, session: Session, ids: Ids, call_name: str
) -> None:
    # An empty key in the settings is the same as none: the test above runs both.
    api_app.dependency_overrides[get_settings] = lambda: keys_settings(
        filter=None, agent=None, human=None
    )
    client = TestClient(api_app)
    before = counts(session)

    for role in Role:
        assert_unauthorized(send(client, CALLS[call_name], ids, bearer(role)))
    assert_unauthorized(send(client, CALLS[call_name], ids, {"Authorization": "Bearer "}))
    assert counts(session) == before


# --- rule 4: the matrix of rights -----------------------------------------------------------


@pytest.mark.db
@pytest.mark.parametrize(("call_name", "role"), CELLS, ids=[f"{c}-{r}" for c, r in CELLS])
def test_rule4_every_cell_of_the_matrix(
    raw: TestClient, session: Session, ids: Ids, call_name: str, role: Role
) -> None:
    call = CALLS[call_name]
    before = counts(session)

    response = send(raw, call, ids, bearer(role))

    refused = FORBIDDEN.get((call_name, role))
    if refused is None:
        assert response.status_code == call.ok, response.text
    else:
        assert response.status_code == 403, response.text
        assert response.json() == {"detail": refused}
        assert counts(session) == before


@pytest.mark.db
@pytest.mark.parametrize(("call_name", "role"), list(FORBIDDEN))
def test_rule4_403_comes_before_an_unknown_id(
    raw: TestClient, session: Session, call_name: str, role: Role
) -> None:
    """Rights are checked before the database is read: an unknown email or case is not 404."""
    unknown = Ids(item=str(uuid.uuid4()), case=str(uuid.uuid4()))
    before = counts(session)
    response = send(raw, CALLS[call_name], unknown, bearer(role))
    assert response.status_code == 403, response.text
    assert response.json() == {"detail": FORBIDDEN[(call_name, role)]}
    assert counts(session) == before


@pytest.mark.db
def test_rule4_agent_store_refused_leaves_no_email(raw: TestClient, session: Session) -> None:
    body = factories.email()
    response = raw.post("/inbound", json=body, headers=bearer(Role.AGENT))
    assert response.status_code == 403, response.text
    session.expire_all()
    stored = session.scalars(
        select(InboundItemRecord).where(InboundItemRecord.message_id == body["message_id"])
    ).all()
    assert stored == []


@pytest.mark.db
def test_rule4_filter_link_refused_leaves_the_email_undecided(
    raw: TestClient, session: Session, ids: Ids
) -> None:
    response = send(raw, CALLS["link"], ids, bearer(Role.FILTER))
    assert response.status_code == 403, response.text
    assert decision_of(session, ids.item) is None
    assert events_of(session, ids.item) == []
    again = send(raw, CALLS["link"], ids, bearer(Role.HUMAN))
    assert again.status_code == 201, again.text


# --- rule 5: no author in the body ----------------------------------------------------------


@pytest.mark.db
@pytest.mark.parametrize("kind", ["noise", "link", "new_case", "flag"])
@pytest.mark.parametrize("author", ["filter", "agent", "human", "robot"])
def test_rule5_decided_by_in_a_decision_body_is_422(
    raw: TestClient, session: Session, ids: Ids, kind: str, author: str
) -> None:
    body = {**_decision(kind)(ids), "decided_by": author}
    before = counts(session)
    response = raw.post(f"/inbound/{ids.item}/decision", json=body, headers=bearer(Role.HUMAN))
    assert response.status_code == 422, response.text
    assert counts(session) == before
    assert decision_of(session, ids.item) is None


@pytest.mark.db
@pytest.mark.parametrize("role", [Role.AGENT, Role.HUMAN])
@pytest.mark.parametrize("author", ["filter", "agent", "human", "robot"])
def test_rule5_created_by_in_a_flag_body_is_422(
    raw: TestClient, session: Session, ids: Ids, role: Role, author: str
) -> None:
    before = counts(session)
    response = raw.post("/flags", json={**_flag(ids), "created_by": author}, headers=bearer(role))
    assert response.status_code == 422, response.text
    assert counts(session) == before


@pytest.mark.db
def test_rule5_the_same_body_without_the_author_is_accepted(raw: TestClient, ids: Ids) -> None:
    response = raw.post(
        f"/inbound/{ids.item}/decision", json=_decision("noise")(ids), headers=bearer(Role.HUMAN)
    )
    assert response.status_code == 201, response.text
    flag = raw.post("/flags", json=_flag(ids), headers=bearer(Role.HUMAN))
    assert flag.status_code == 201, flag.text


# --- rule 6: the author is the role of the key ---------------------------------------------

DECISION_AUTHORS = [("noise", role) for role in Role] + [
    (kind, role) for kind in ("link", "new_case", "flag") for role in (Role.AGENT, Role.HUMAN)
]


@pytest.mark.db
@pytest.mark.parametrize(("kind", "role"), DECISION_AUTHORS)
def test_rule6_decision_event_names_the_role_of_the_key(
    raw: TestClient, session: Session, ids: Ids, kind: str, role: Role
) -> None:
    response = send(raw, CALLS[kind], ids, bearer(role))
    assert response.status_code == 201, response.text
    [event] = events_of(session, ids.item)
    assert event.payload["decided_by"] == role.value
    if kind == "flag":
        session.expire_all()
        flag = session.get(CaseFlag, uuid.UUID(response.json()["flag_id"]))
        assert flag is not None
        assert flag.created_by == role.value


@pytest.mark.db
@pytest.mark.parametrize("role", [Role.AGENT, Role.HUMAN])
def test_rule6_flag_event_and_answer_name_the_role_of_the_key(
    raw: TestClient, session: Session, ids: Ids, role: Role
) -> None:
    response = raw.post("/flags", json=_flag(ids), headers=bearer(role))
    assert response.status_code == 201, response.text
    assert response.json()["created_by"] == role.value
    session.expire_all()
    flag = session.get(CaseFlag, uuid.UUID(response.json()["id"]))
    assert flag is not None
    assert flag.created_by == role.value
    [event] = [e for e in events_of(session, ids.item) if e.type == "flag_raised"]
    assert event.payload["created_by"] == role.value


# --- rule 7: the threshold follows the agent's key ------------------------------------------


@pytest.mark.db
@pytest.mark.parametrize("kind", ["link", "new_case"])
@pytest.mark.parametrize("confidence", [None, 0.79])
def test_rule7_agent_key_below_the_threshold_is_422_and_writes_nothing(
    raw: TestClient, session: Session, ids: Ids, kind: str, confidence: float | None
) -> None:
    body = _decision(kind)(ids)
    body.pop("confidence")
    if confidence is not None:
        body["confidence"] = confidence
    before = counts(session)

    response = raw.post(f"/inbound/{ids.item}/decision", json=body, headers=bearer(Role.AGENT))

    assert response.status_code == 422, response.text
    assert response.json() == {"detail": f"an agent's {kind} needs confidence >= 0.8"}
    assert counts(session) == before
    assert decision_of(session, ids.item) is None


@pytest.mark.db
@pytest.mark.parametrize("kind", ["link", "new_case"])
@pytest.mark.parametrize("confidence", [0.8, 0.95, 1.0])
def test_rule7_agent_key_at_or_above_the_threshold_passes(
    raw: TestClient, session: Session, ids: Ids, kind: str, confidence: float
) -> None:
    body = {**_decision(kind)(ids), "confidence": confidence}
    response = raw.post(f"/inbound/{ids.item}/decision", json=body, headers=bearer(Role.AGENT))
    assert response.status_code == 201, response.text
    assert decision_of(session, ids.item) == kind


@pytest.mark.db
@pytest.mark.parametrize("kind", ["link", "new_case"])
@pytest.mark.parametrize("confidence", [None, 0.79])
def test_rule7_human_key_has_no_threshold(
    raw: TestClient, session: Session, ids: Ids, kind: str, confidence: float | None
) -> None:
    body = _decision(kind)(ids)
    body.pop("confidence")
    if confidence is not None:
        body["confidence"] = confidence
    response = raw.post(f"/inbound/{ids.item}/decision", json=body, headers=bearer(Role.HUMAN))
    assert response.status_code == 201, response.text
    [event] = events_of(session, ids.item)
    assert event.payload["decided_by"] == "human"


@pytest.mark.db
@pytest.mark.parametrize("kind", ["noise", "flag"])
def test_rule7_agent_key_needs_no_confidence_for_noise_or_flag(
    raw: TestClient, ids: Ids, kind: str
) -> None:
    response = send(raw, CALLS[kind], ids, bearer(Role.AGENT))
    assert response.status_code == 201, response.text


# --- rule 13: an agent's noise becomes a flag for a human -----------------------------------

AGENT_NOISE_REASON = "looks like an auto-reply"


def _agent_noise(case_id: str | None = None) -> dict[str, Any]:
    body: dict[str, Any] = {"kind": "noise", "reason": AGENT_NOISE_REASON}
    if case_id is not None:
        body["case_id"] = case_id
    return body


def _record(session: Session, item_id: str) -> InboundItemRecord:
    session.expire_all()
    record = session.get(InboundItemRecord, uuid.UUID(item_id))
    assert record is not None
    return record


def _flags_of(session: Session, item_id: str) -> list[CaseFlag]:
    session.expire_all()
    return list(session.scalars(select(CaseFlag).where(CaseFlag.inbound_item_id == item_id)))


def _assert_agent_noise_flag(
    raw: TestClient, session: Session, ids: Ids, case_id: str | None
) -> None:
    response = raw.post(
        f"/inbound/{ids.item}/decision", json=_agent_noise(case_id), headers=bearer(Role.AGENT)
    )

    assert response.status_code == 201, response.text
    answer = response.json()
    assert answer["kind"] == "flag"
    assert answer["duplicate"] is False
    assert answer["flag_id"]
    [flag] = _flags_of(session, ids.item)
    assert str(flag.id) == answer["flag_id"]
    assert flag.kind == "agent_noise"
    assert flag.severity == "hard"
    assert str(flag.inbound_item_id) == ids.item
    assert (str(flag.case_id) if flag.case_id is not None else None) == case_id
    assert flag.reason == AGENT_NOISE_REASON
    assert flag.created_by == "agent"
    record = _record(session, ids.item)
    assert record.classification == "noise"
    assert record.case_id is None
    assert record.decision == "flag"
    [event] = events_of(session, ids.item)
    assert event.type == "flag_raised"
    assert event.payload["decision"] == "flag"
    assert event.payload["decided_by"] == "agent"
    assert event.payload["kind"] == "agent_noise"


@pytest.mark.db
def test_rule13_agent_noise_without_a_case_is_a_hard_agent_noise_flag(
    raw: TestClient, session: Session, ids: Ids
) -> None:
    _assert_agent_noise_flag(raw, session, ids, None)


@pytest.mark.db
def test_rule13_agent_noise_with_an_open_case_flags_it_and_leaves_the_email_out(
    raw: TestClient, session: Session, ids: Ids
) -> None:
    _assert_agent_noise_flag(raw, session, ids, ids.case)
    session.expire_all()
    threads = session.scalars(
        select(func.count()).select_from(CaseThread).where(CaseThread.case_id == ids.case)
    ).one()
    assert threads == 1  # only the thread the case was seeded with


@pytest.mark.db
@pytest.mark.parametrize("with_case", [False, True])
def test_rule13_agent_noise_again_is_a_duplicate_with_no_new_flag_or_event(
    raw: TestClient, session: Session, ids: Ids, with_case: bool
) -> None:
    body = _agent_noise(ids.case if with_case else None)
    path = f"/inbound/{ids.item}/decision"
    first = raw.post(path, json=body, headers=bearer(Role.AGENT))
    assert first.status_code == 201, first.text
    before = counts(session)

    second = raw.post(path, json=body, headers=bearer(Role.AGENT))

    assert second.status_code == 200, second.text
    assert second.json() == {**first.json(), "duplicate": True}
    assert second.json()["kind"] == "flag"
    assert counts(session) == before
    assert len(_flags_of(session, ids.item)) == 1
    assert [e.type for e in events_of(session, ids.item)] == ["flag_raised"]


@pytest.mark.db
@pytest.mark.parametrize("role", [Role.FILTER, Role.HUMAN])
@pytest.mark.parametrize("with_case", [False, True])
def test_rule13_noise_with_the_filter_or_human_key_is_noise_without_a_flag(
    raw: TestClient, session: Session, ids: Ids, role: Role, with_case: bool
) -> None:
    body = _agent_noise(ids.case if with_case else None)
    flags_before = counts(session)["case_flags"]

    response = raw.post(f"/inbound/{ids.item}/decision", json=body, headers=bearer(role))

    assert response.status_code == 201, response.text
    assert response.json()["kind"] == "noise"
    assert response.json().get("flag_id") is None
    assert counts(session)["case_flags"] == flags_before
    assert _flags_of(session, ids.item) == []
    record = _record(session, ids.item)
    assert record.decision == "noise"
    assert record.classification == "noise"
    [event] = events_of(session, ids.item)
    assert event.type == "noise_received"
    assert event.payload["decided_by"] == role.value


# --- rule 8: settings -----------------------------------------------------------------------


def test_rule8_keys_are_secret_settings_read_from_their_environment_variables(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for role in Role:
        monkeypatch.setenv(f"API_KEY_{role.value.upper()}", API_KEYS[role])
    settings = Settings(_env_file=None)
    for role in Role:
        value = getattr(settings, f"api_key_{role.value}")
        assert isinstance(value, SecretStr)
        assert value.get_secret_value() == API_KEYS[role]
        assert API_KEYS[role] not in repr(settings)


@pytest.mark.parametrize("role", list(Role))
@pytest.mark.parametrize("length", [1, 16, 31])
def test_rule8_a_key_shorter_than_32_characters_is_refused(role: Role, length: int) -> None:
    with pytest.raises(ValidationError):
        keys_settings(**{role.value: "k" * length})


@pytest.mark.parametrize("role", list(Role))
@pytest.mark.parametrize("length", [32, 43, 64])
def test_rule8_a_key_of_32_characters_or_more_is_accepted(role: Role, length: int) -> None:
    settings = keys_settings(**{role.value: "k" * length})
    value = getattr(settings, f"api_key_{role.value}")
    assert value is not None
    assert value.get_secret_value() == "k" * length


@pytest.mark.parametrize(
    ("first", "second"), [("filter", "agent"), ("filter", "human"), ("agent", "human")]
)
def test_rule8_the_same_key_for_two_roles_is_refused(first: str, second: str) -> None:
    with pytest.raises(ValidationError):
        keys_settings(**{first: VALID_LENGTH_KEY, second: VALID_LENGTH_KEY})


def test_rule8_the_same_key_for_three_roles_is_refused() -> None:
    with pytest.raises(ValidationError):
        keys_settings(filter=VALID_LENGTH_KEY, agent=VALID_LENGTH_KEY, human=VALID_LENGTH_KEY)


def test_rule8_an_empty_key_is_not_set(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = keys_settings(filter="", agent="", human=API_KEYS[Role.HUMAN])
    assert settings.api_key_filter is None
    assert settings.api_key_agent is None
    for role in Role:
        monkeypatch.setenv(f"API_KEY_{role.value.upper()}", "")
    from_env = Settings(_env_file=None)
    assert (from_env.api_key_filter, from_env.api_key_agent, from_env.api_key_human) == (
        None,
        None,
        None,
    )


def test_rule8_no_key_at_all_is_valid_settings() -> None:
    settings = keys_settings()
    assert (settings.api_key_filter, settings.api_key_agent, settings.api_key_human) == (
        None,
        None,
        None,
    )


# --- rule 9: hmac.compare_digest; the key goes nowhere -------------------------------------


@pytest.fixture
def compare_spy(monkeypatch: pytest.MonkeyPatch) -> list[tuple[object, object]]:
    """Every call of `hmac.compare_digest` while the test runs, with its two arguments."""
    calls: list[tuple[object, object]] = []
    real = hmac.compare_digest

    def spy(a: Any, b: Any) -> bool:
        calls.append((a, b))
        return real(a, b)

    monkeypatch.setattr(hmac, "compare_digest", spy)
    auth = importlib.import_module("mca_intake.api.auth")
    if hasattr(auth, "compare_digest"):
        monkeypatch.setattr(auth, "compare_digest", spy)
    return calls


def _as_text(value: object) -> str:
    return value.decode() if isinstance(value, bytes) else str(value)


@pytest.mark.db
def test_rule9_a_known_key_is_compared_with_hmac_compare_digest(
    raw: TestClient, ids: Ids, compare_spy: list[tuple[object, object]]
) -> None:
    response = send(raw, CALLS["get_case"], ids, bearer(Role.AGENT))
    assert response.status_code == 200, response.text
    compared = {_as_text(v) for pair in compare_spy for v in pair}
    assert API_KEYS[Role.AGENT] in compared


@pytest.mark.db
@pytest.mark.parametrize("presented", ["short", UNKNOWN_KEY, "x" * 200])
def test_rule9_an_unknown_key_is_compared_with_every_key_whatever_its_length(
    raw: TestClient, ids: Ids, compare_spy: list[tuple[object, object]], presented: str
) -> None:
    response = send(raw, CALLS["get_case"], ids, {"Authorization": f"Bearer {presented}"})
    assert_unauthorized(response)
    compared = {_as_text(v) for pair in compare_spy for v in pair}
    assert {API_KEYS[role] for role in Role} <= compared


def _assert_no_key_in(text: str) -> None:
    for key in API_KEYS.values():
        assert key not in text


def _assert_no_key_logged(caplog: pytest.LogCaptureFixture) -> None:
    _assert_no_key_in(caplog.text)
    for record in caplog.records:
        _assert_no_key_in(repr(record.__dict__))
    assert UNKNOWN_KEY not in caplog.text
    for record in caplog.records:
        assert UNKNOWN_KEY not in repr(record.__dict__)
        assert "Authorization" not in record.getMessage()


@pytest.mark.db
def test_rule9_no_key_in_logs_or_answers_on_401(
    raw: TestClient, ids: Ids, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG):
        unknown = send(raw, CALLS["noise"], ids, {"Authorization": f"Bearer {UNKNOWN_KEY}"})
        cut = send(raw, CALLS["noise"], ids, {"Authorization": f"Basic {API_KEYS[Role.HUMAN]}"})
    for response in (unknown, cut):
        assert_unauthorized(response)
        _assert_no_key_in(response.text + str(response.headers))
        assert UNKNOWN_KEY not in response.text + str(response.headers)
    _assert_no_key_logged(caplog)


@pytest.mark.db
def test_rule9_no_key_in_logs_or_answers_on_403(
    raw: TestClient, ids: Ids, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG):
        store = send(raw, CALLS["store"], ids, bearer(Role.AGENT))
        link = send(raw, CALLS["link"], ids, bearer(Role.FILTER))
    for response in (store, link):
        assert response.status_code == 403, response.text
        _assert_no_key_in(response.text + str(response.headers))
    _assert_no_key_logged(caplog)


@pytest.mark.db
def test_rule9_no_key_in_logs_or_answers_on_success(
    raw: TestClient, session: Session, caplog: pytest.LogCaptureFixture
) -> None:
    fresh = {name: seed_ids(session) for name in CALLS}
    with caplog.at_level(logging.DEBUG):
        responses = [send(raw, CALLS[name], fresh[name], bearer(Role.HUMAN)) for name in CALLS]
    for response in responses:
        assert response.status_code in (200, 201), response.text
        _assert_no_key_in(response.text + str(response.headers))
    _assert_no_key_logged(caplog)


@pytest.mark.db
def test_rule9_401_and_403_are_logged_as_warnings_with_method_and_path(
    raw: TestClient, ids: Ids, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG):
        caplog.clear()
        assert_unauthorized(raw.get("/inbound/new"))
        unauthorized = [r for r in caplog.records if r.levelno == logging.WARNING]
        caplog.clear()
        assert raw.post("/flags", json=_flag(ids), headers=bearer(Role.FILTER)).status_code == 403
        forbidden = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert any("GET" in r.getMessage() and "/inbound/new" in r.getMessage() for r in unauthorized)
    assert any(
        "POST" in r.getMessage() and "/flags" in r.getMessage() and "filter" in r.getMessage()
        for r in forbidden
    )


# --- rule 10: IntakeApiClient and the filter with the filter's key --------------------------


def _filter_client(api_app: FastAPI, role: Role | None) -> tuple[TestClient, list[httpx.Request]]:
    """A test client that sends the key of `role` (none for None), recording every request."""
    sent: list[httpx.Request] = []
    client = TestClient(api_app, headers=bearer(role) if role is not None else None)
    client.event_hooks = {"request": [sent.append], "response": []}
    return client, sent


@pytest.mark.db
def test_rule10_filter_runs_end_to_end_with_the_filter_key(
    api_app: FastAPI, session: Session
) -> None:
    client, sent = _filter_client(api_app, Role.FILTER)
    auto_reply = parse_eml(FIXTURES / "case_08" / "01_auto_reply.eml", source="folder")
    submission = parse_eml(FIXTURES / "case_01" / "01_submission.eml", source="folder")

    results = run_filter(ListSource(submission, auto_reply), IntakeApiClient(client))

    assert [r.outcome for r in results] == ["agent", "noise"]
    assert sent
    assert {r.headers.get("Authorization") for r in sent} == {bearer(Role.FILTER)["Authorization"]}
    decisions = [r for r in sent if r.url.path.endswith("/decision")]
    assert len(decisions) == 1
    assert "decided_by" not in decisions[0].read().decode()
    noise_id = str(results[1].inbound_item_id)
    [event] = events_of(session, noise_id)
    assert (event.type, event.payload["decided_by"]) == ("noise_received", "filter")


@pytest.mark.db
@pytest.mark.parametrize("role", [None, Role.AGENT])
def test_rule10_filter_without_its_key_stops_at_the_first_call(
    api_app: FastAPI, session: Session, role: Role | None
) -> None:
    """Without a key the API answers 401, with the agent's key 403 on the first call.

    The first call for an email with raw bytes is the upload of those bytes.
    """
    client, sent = _filter_client(api_app, role)
    auto_reply = parse_eml(FIXTURES / "case_08" / "01_auto_reply.eml", source="folder")
    raw_sha256 = hashlib.sha256((FIXTURES / "case_08" / "01_auto_reply.eml").read_bytes())
    before = counts(session)

    with pytest.raises(IntakeApiError) as raised:
        run_filter(ListSource(auto_reply), IntakeApiClient(client))

    assert [(r.method, r.url.path) for r in sent] == [("PUT", f"/blobs/{raw_sha256.hexdigest()}")]
    assert counts(session) == before
    _assert_no_key_in(str(raised.value))


def test_rule10_record_noise_sends_the_key_and_no_author() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(201, json={})

    http = httpx.Client(
        transport=httpx.MockTransport(handler),
        base_url="http://api.test",
        headers=bearer(Role.FILTER),
    )
    item_id, case_id = uuid.uuid4(), uuid.uuid4()

    IntakeApiClient(http).record_noise(item_id, case_id, "Auto-Submitted: auto-replied")

    [request] = seen
    assert request.headers["Authorization"] == f"Bearer {API_KEYS[Role.FILTER]}"
    body = httpx.Response(200, content=request.read()).json()
    assert body == {
        "kind": "noise",
        "confidence": None,
        "case_id": str(case_id),
        "reason": "Auto-Submitted: auto-replied",
    }


@pytest.mark.parametrize("status", [401, 403])
def test_rule10_a_refused_key_is_not_in_the_client_error(
    status: int, caplog: pytest.LogCaptureFixture
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json={"detail": "nope"})

    http = httpx.Client(
        transport=httpx.MockTransport(handler),
        base_url="http://api.test",
        headers=bearer(Role.FILTER),
    )
    with caplog.at_level(logging.DEBUG), pytest.raises(IntakeApiError) as raised:
        IntakeApiClient(http).record_noise(uuid.uuid4(), None, "r")
    assert API_KEYS[Role.FILTER] not in str(raised.value)
    assert API_KEYS[Role.FILTER] not in caplog.text


# --- rule 11: make keys ---------------------------------------------------------------------

KEY_LINE = re.compile(r"^API_KEY_(FILTER|AGENT|HUMAN)=([A-Za-z0-9_-]+)$")
SKIPPED_DIRS = {
    ".git",
    ".venv",
    "venv",
    "__pycache__",
    ".mypy_cache",
    ".ruff_cache",
    ".pytest_cache",
    ".hypothesis",
}


def _tree(root: Path) -> dict[str, tuple[int, int]]:
    """Every file under `root` with its size and modification time, but tool caches."""
    files: dict[str, tuple[int, int]] = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIPPED_DIRS]
        for name in filenames:
            path = Path(dirpath) / name
            stat = path.stat()
            files[str(path.relative_to(root))] = (stat.st_size, stat.st_mtime_ns)
    return files


def _make_keys() -> list[str]:
    make = shutil.which("make")
    if make is None:  # pragma: no cover - CI has make
        pytest.skip("make is not installed")
    result = subprocess.run(
        [make, "keys"], cwd=ROOT, capture_output=True, text=True, timeout=60, check=False
    )
    assert result.returncode == 0, result.stderr
    return [line for line in result.stdout.splitlines() if line.startswith("API_KEY_")]


def test_rule11_make_keys_prints_three_distinct_urlsafe_keys_and_writes_no_file() -> None:
    before = _tree(ROOT)

    lines = _make_keys()

    assert _tree(ROOT) == before
    assert [line.split("=", 1)[0] for line in lines] == [
        "API_KEY_FILTER",
        "API_KEY_AGENT",
        "API_KEY_HUMAN",
    ]
    values = []
    for line in lines:
        match = KEY_LINE.match(line)
        assert match is not None, line
        values.append(match.group(2))
    assert all(len(value) >= 43 for value in values)
    assert len(set(values)) == 3


def test_rule11_make_keys_gives_new_keys_on_each_run() -> None:
    first = _make_keys()
    second = _make_keys()
    assert len(first) == len(second) == 3
    assert not set(first) & set(second)


def test_rule11_make_keys_output_is_valid_settings() -> None:
    values = dict(line.split("=", 1) for line in _make_keys())
    settings = keys_settings(
        filter=values["API_KEY_FILTER"],
        agent=values["API_KEY_AGENT"],
        human=values["API_KEY_HUMAN"],
    )
    assert settings.api_key_agent is not None
    assert settings.api_key_agent.get_secret_value() == values["API_KEY_AGENT"]


def test_rule11_env_example_lists_the_three_keys_empty() -> None:
    lines = (ROOT / ".env.example").read_text(encoding="utf-8").splitlines()
    for name in ("API_KEY_FILTER", "API_KEY_AGENT", "API_KEY_HUMAN"):
        assert f"{name}=" in lines, name
    assert any("make keys" in line for line in lines if line.lstrip().startswith("#"))
