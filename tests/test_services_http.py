"""Implementer's own checks of how the API turns service errors into HTTP answers."""

from typing import Annotated, Any

import pytest
from fastapi import Depends
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from factories import api_settings, bearer, email, new_message_id
from mca_intake.api.app import create_app
from mca_intake.api.deps import SessionDep, get_session
from mca_intake.config import get_settings
from mca_intake.db.models import Case, Event, InboundItemRecord
from mca_intake.domain import Role
from mca_intake.errors import ConflictError, NotFoundError, ValidationFailed


class OddConflictError(ConflictError):
    """A subclass gets the status of its base."""


@pytest.mark.db
@pytest.mark.parametrize(
    ("error", "code"),
    [
        (NotFoundError("case not found"), 404),
        (ConflictError("case is closed"), 409),
        (OddConflictError("odd"), 409),
        (ValidationFailed("an agent's link needs confidence >= 0.8"), 422),
    ],
)
def test_a_service_error_answers_its_status_with_the_message_as_detail(
    session: Session, error: Exception, code: int
) -> None:
    app = create_app()

    @app.post("/boom")
    def boom(session: SessionDep) -> dict[str, Any]:
        session.add(InboundItemRecord(source="t", external_id="x", sender="s"))
        raise error

    app.dependency_overrides[get_session] = lambda: session
    app.dependency_overrides[get_settings] = api_settings
    response = TestClient(app, headers=bearer(Role.HUMAN)).post("/boom")
    assert response.status_code == code
    assert response.json() == {"detail": str(error)}
    assert not session.new  # the handler rolled the request's session back


@pytest.mark.db
def test_a_route_with_get_session_directly_is_rolled_back_on_a_service_error(
    session: Session,
) -> None:
    app = create_app()

    @app.post("/boom")
    def boom(db: Annotated[Session, Depends(get_session)]) -> dict[str, Any]:
        db.add(Case(source="test", company_name="Rollback Probe LLC"))
        db.flush()
        raise ConflictError("case is closed")

    app.dependency_overrides[get_session] = lambda: session
    app.dependency_overrides[get_settings] = api_settings
    response = TestClient(app, headers=bearer(Role.HUMAN)).post("/boom")
    assert response.status_code == 409
    assert response.json() == {"detail": "case is closed"}
    stored = session.scalars(select(Case).where(Case.company_name == "Rollback Probe LLC")).all()
    assert stored == []


@pytest.mark.db
def test_external_id_conflict_is_409_and_leaves_nothing(
    client: TestClient, session: Session
) -> None:
    first = email()
    assert client.post("/inbound", json=first).status_code == 201
    count = session.scalar(select(func.count()).select_from(Event))
    second = {**first, "message_id": new_message_id()}
    response = client.post("/inbound", json=second)
    assert response.status_code == 409
    assert response.json() == {
        "detail": "external_id is already used by an email with another Message-ID"
    }
    assert session.scalar(select(func.count()).select_from(Event)) == count
    stored = session.scalars(
        select(InboundItemRecord).where(InboundItemRecord.message_id == second["message_id"])
    ).all()
    assert stored == []
