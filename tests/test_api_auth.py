"""Unit tests of `api.auth`: Bearer parsing, key comparison, 401/403 and the role matrix."""

import logging
import uuid
from collections.abc import Iterator
from typing import Annotated

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from mca_intake.api import auth
from mca_intake.api.app import create_app
from mca_intake.api.auth import (
    MAX_AUTHORIZATION_LENGTH,
    RoleDep,
    bearer_token,
    current_role,
    require_role,
)
from mca_intake.config import Settings, get_settings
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


def test_a_long_header_is_not_compared(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(a: bytes, b: bytes) -> bool:
        raise AssertionError("compared")

    monkeypatch.setattr(auth.hmac, "compare_digest", fail)
    response = tiny_app(ALL_KEYS).get("/who", headers=bearer("x" * MAX_AUTHORIZATION_LENGTH))
    assert response.status_code == 401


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


@pytest.mark.parametrize("kind", ["link", "new_case"])
def test_an_agents_unsure_link_or_new_case_is_422(app_client: TestClient, kind: str) -> None:
    body = {"kind": kind, "confidence": 0.79}
    body |= {"case_id": CASE} if kind == "link" else {"company": "Acme"}
    response = app_client.post(f"/inbound/{ITEM}/decision", json=body, headers=bearer(AGENT_KEY))
    assert response.status_code == 422
    assert response.json() == {"detail": f"an agent's {kind} needs confidence >= 0.8"}
