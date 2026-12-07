"""Unit tests of `api.auth`: Bearer parsing, key comparison, 401/403 and the role matrix."""

import logging
import uuid
from collections.abc import Iterator
from typing import Annotated

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from mca_intake.api import auth
from mca_intake.api.app import create_app
from mca_intake.api.auth import (
    MAX_AUTHORIZATION_LENGTH,
    RoleDep,
    bearer_token,
    configured_keys,
    current_role,
    require_role,
    role_of_token,
)
from mca_intake.api.deps import get_session
from mca_intake.config import Settings, get_settings
from mca_intake.db.models import Event
from mca_intake.domain import Role

FILTER_KEY = "f" * 40
AGENT_KEY = "a" * 40
HUMAN_KEY = "h" * 40
KEYS = {Role.FILTER: FILTER_KEY, Role.AGENT: AGENT_KEY, Role.HUMAN: HUMAN_KEY}


def settings(**keys: str) -> Settings:
    """Settings with the given keys and nothing read from `.env`."""
    return Settings(_env_file=None, **keys)  # type: ignore[call-arg]  # pydantic-settings init arg


ALL_KEYS = settings(api_key_filter=FILTER_KEY, api_key_agent=AGENT_KEY, api_key_human=HUMAN_KEY)


def bearer(key: str) -> dict[str, str]:
    """The Authorization header of a key."""
    return {"Authorization": f"Bearer {key}"}


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        (None, None),
        ("", None),
        ("Bearer", None),
        ("Bearer   ", None),
        ("Basic abc", None),
        ("Bearer abc", "abc"),
        ("bearer abc", "abc"),
        ("Bearer " + "x" * (MAX_AUTHORIZATION_LENGTH - 7), "x" * (MAX_AUTHORIZATION_LENGTH - 7)),
        ("Bearer " + "x" * (MAX_AUTHORIZATION_LENGTH - 6), None),
    ],
)
def test_bearer_token_reads_only_a_bearer_header_of_limited_length(
    header: str | None, expected: str | None
) -> None:
    assert bearer_token(header) == expected


def test_configured_keys_skip_roles_without_a_key() -> None:
    only_agent = settings(api_key_agent=AGENT_KEY)
    assert [role for role, _ in configured_keys(only_agent)] == [Role.AGENT]
    assert [role for role, _ in configured_keys(ALL_KEYS)] == [Role.FILTER, Role.AGENT, Role.HUMAN]


def test_role_of_token_compares_every_key(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[bytes] = []
    real = auth.hmac.compare_digest

    def counting(a: bytes, b: bytes) -> bool:
        calls.append(b)
        return real(a, b)

    monkeypatch.setattr(auth.hmac, "compare_digest", counting)
    keys = configured_keys(ALL_KEYS)
    assert role_of_token(FILTER_KEY, keys) == Role.FILTER
    assert len(calls) == 3
    assert role_of_token(HUMAN_KEY, keys) == Role.HUMAN
    assert role_of_token("nope", keys) is None
    assert role_of_token("é" * 40, keys) is None


def tiny_app(config: Settings) -> TestClient:
    """An app with one route open to every role and one only for the human."""
    app = FastAPI(dependencies=[Depends(current_role)])

    @app.get("/who")
    def who(role: RoleDep) -> str:
        return role.value

    @app.get("/human-only")
    def human_only(
        role: Annotated[Role, Depends(require_role(Role.HUMAN, action="do this"))],
    ) -> str:
        return role.value

    app.dependency_overrides[get_settings] = lambda: config
    return TestClient(app)


@pytest.mark.parametrize("role", list(Role))
def test_a_key_gives_its_role(role: Role) -> None:
    response = tiny_app(ALL_KEYS).get("/who", headers=bearer(KEYS[role]))
    assert response.status_code == 200
    assert response.json() == role.value


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Basic " + FILTER_KEY},
        {"Authorization": "Bearer "},
        bearer("unknown-key-" + "x" * 40),
        bearer(FILTER_KEY + "x" * MAX_AUTHORIZATION_LENGTH),
    ],
)
def test_a_missing_or_unknown_key_is_401(headers: dict[str, str]) -> None:
    response = tiny_app(ALL_KEYS).get("/who", headers=headers)
    assert response.status_code == 401
    assert response.json() == {"detail": "missing or invalid API key"}
    assert response.headers["WWW-Authenticate"] == "Bearer"


def test_a_long_header_is_not_compared(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(a: bytes, b: bytes) -> bool:
        raise AssertionError("compared")

    monkeypatch.setattr(auth.hmac, "compare_digest", fail)
    response = tiny_app(ALL_KEYS).get("/who", headers=bearer("x" * MAX_AUTHORIZATION_LENGTH))
    assert response.status_code == 401


def test_a_role_without_a_key_is_not_accepted() -> None:
    client = tiny_app(settings(api_key_agent=AGENT_KEY))
    assert client.get("/who", headers=bearer(AGENT_KEY)).status_code == 200
    assert client.get("/who", headers=bearer(FILTER_KEY)).status_code == 401
    assert tiny_app(settings()).get("/who", headers=bearer(AGENT_KEY)).status_code == 401


def test_another_role_is_403_and_the_key_is_never_logged(caplog: pytest.LogCaptureFixture) -> None:
    client = tiny_app(ALL_KEYS)
    with caplog.at_level(logging.DEBUG):
        forbidden = client.get("/human-only", headers=bearer(AGENT_KEY))
        unknown = client.get("/human-only", headers=bearer(AGENT_KEY + "x"))
        allowed = client.get("/human-only", headers=bearer(HUMAN_KEY))
    assert forbidden.status_code == 403
    assert forbidden.json() == {"detail": "role agent may not do this"}
    assert unknown.status_code == 401
    assert allowed.status_code == 200
    assert "role=agent" in caplog.text
    assert "GET /human-only" in caplog.text
    for key in KEYS.values():
        assert key not in caplog.text
        assert key not in forbidden.text + unknown.text + allowed.text


@pytest.fixture
def app_client() -> Iterator[TestClient]:
    """The real app with the three known keys; no request reaches the database."""
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: ALL_KEYS
    yield TestClient(app)
    app.dependency_overrides.clear()


ITEM = str(uuid.uuid4())
CASE = str(uuid.uuid4())


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/inbound"),
        ("GET", "/inbound/new"),
        ("GET", f"/inbound/{ITEM}"),
        ("GET", f"/inbound/{ITEM}/candidates"),
        ("GET", "/cases?company=Acme"),
        ("GET", f"/cases/{CASE}"),
        ("POST", f"/inbound/{ITEM}/decision"),
        ("POST", "/flags"),
    ],
)
def test_every_route_needs_a_key(app_client: TestClient, method: str, path: str) -> None:
    response = app_client.request(method, path, json={})
    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"


@pytest.mark.parametrize(
    ("key", "method", "path", "body", "detail"),
    [
        (AGENT_KEY, "POST", "/inbound", {}, "role agent may not store emails"),
        (
            FILTER_KEY,
            "POST",
            f"/inbound/{ITEM}/decision",
            {"kind": "link", "case_id": CASE, "confidence": 0.9},
            "role filter may not record a link decision",
        ),
        (
            FILTER_KEY,
            "POST",
            f"/inbound/{ITEM}/decision",
            {"kind": "new_case", "company": "Acme", "confidence": 0.9},
            "role filter may not record a new_case decision",
        ),
        (
            FILTER_KEY,
            "POST",
            f"/inbound/{ITEM}/decision",
            {"kind": "flag", "flag_kind": "x", "classification": "reply"},
            "role filter may not record a flag decision",
        ),
        (
            FILTER_KEY,
            "POST",
            "/flags",
            {"case_id": CASE, "kind": "x", "severity": "soft"},
            "role filter may not raise flags",
        ),
    ],
)
def test_a_role_outside_the_matrix_is_403(
    app_client: TestClient, key: str, method: str, path: str, body: object, detail: str
) -> None:
    response = app_client.request(method, path, json=body, headers=bearer(key))
    assert response.status_code == 403
    assert response.json() == {"detail": detail}


@pytest.mark.parametrize(
    ("path", "body"),
    [
        (f"/inbound/{ITEM}/decision", {"kind": "noise", "decided_by": "human"}),
        ("/flags", {"case_id": CASE, "kind": "x", "severity": "soft", "created_by": "human"}),
    ],
)
def test_an_author_in_the_body_is_422(app_client: TestClient, path: str, body: object) -> None:
    assert app_client.post(path, json=body, headers=bearer(AGENT_KEY)).status_code == 422


@pytest.mark.parametrize("kind", ["link", "new_case"])
def test_an_agents_unsure_link_or_new_case_is_422(app_client: TestClient, kind: str) -> None:
    body = {"kind": kind, "confidence": 0.79}
    body |= {"case_id": CASE} if kind == "link" else {"company": "Acme"}
    response = app_client.post(f"/inbound/{ITEM}/decision", json=body, headers=bearer(AGENT_KEY))
    assert response.status_code == 422
    assert response.json() == {"detail": f"an agent's {kind} needs confidence >= 0.8"}


@pytest.fixture
def db_client(session: Session) -> Iterator[TestClient]:
    """The real app with the three known keys on the test's session."""
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: ALL_KEYS
    app.dependency_overrides[get_session] = lambda: session
    yield TestClient(app)
    app.dependency_overrides.clear()


def store_email(client: TestClient) -> str:
    """Store a minimal email with the filter's key; its id."""
    body = {
        "source": "test",
        "external_id": str(uuid.uuid4()),
        "sender": "broker@example.com",
        "received_at": "2026-01-01T00:00:00+00:00",
    }
    response = client.post("/inbound", json=body, headers=bearer(FILTER_KEY))
    assert response.status_code == 201
    return str(response.json()["id"])


@pytest.mark.db
def test_the_author_of_a_decision_and_a_flag_is_the_key(
    db_client: TestClient, session: Session
) -> None:
    item_id = store_email(db_client)
    decided = db_client.post(
        f"/inbound/{item_id}/decision", json={"kind": "noise"}, headers=bearer(FILTER_KEY)
    )
    assert decided.status_code == 201
    flag = db_client.post(
        "/flags",
        json={"inbound_item_id": item_id, "kind": "x", "severity": "soft"},
        headers=bearer(AGENT_KEY),
    )
    assert flag.status_code == 201
    assert flag.json()["created_by"] == "agent"
    authors = {
        event.type: event.payload.get("decided_by") or event.payload.get("created_by")
        for event in session.scalars(select(Event))
        if event.payload.get("inbound_item_id") == item_id
    }
    assert authors["noise_received"] == "filter"
    assert authors["flag_raised"] == "agent"


@pytest.mark.db
def test_a_humans_new_case_needs_no_confidence(db_client: TestClient) -> None:
    item_id = store_email(db_client)
    response = db_client.post(
        f"/inbound/{item_id}/decision",
        json={"kind": "new_case", "company": "Acme"},
        headers=bearer(HUMAN_KEY),
    )
    assert response.status_code == 201
