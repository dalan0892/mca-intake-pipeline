"""Implementer's own checks of the author (`actor`) of decisions and flags in the services."""

import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from factories import seed_email
from mca_intake.db.models import Event
from mca_intake.domain import DecisionKind, Role
from mca_intake.errors import ConflictError, NotFoundError, ValidationFailed
from mca_intake.services.decisions import (
    DecisionIn,
    FlagIn,
    confidence_problem,
    create_flag,
    record_decision,
)


def item_events(session: Session, item_id: uuid.UUID) -> list[Event]:
    return list(
        session.scalars(
            select(Event)
            .where(Event.payload["inbound_item_id"].astext == str(item_id))
            .order_by(Event.created_at, Event.id)
        )
    )


@pytest.mark.parametrize(
    ("kind", "confidence", "actor", "expected"),
    [
        ("link", 0.79, Role.AGENT, "an agent's link needs confidence >= 0.8"),
        ("new_case", None, Role.AGENT, "an agent's new_case needs confidence >= 0.8"),
        ("link", 0.8, Role.AGENT, None),
        ("noise", None, Role.AGENT, None),
        ("link", None, Role.HUMAN, None),
        ("new_case", 0.1, Role.FILTER, None),
    ],
)
def test_confidence_problem_applies_to_an_agents_link_and_new_case(
    kind: str, confidence: float | None, actor: Role, expected: str | None
) -> None:
    assert confidence_problem(DecisionKind(kind), confidence, actor) == expected


@pytest.mark.db
def test_a_link_without_a_case_is_not_found(session: Session) -> None:
    item_id = seed_email(session)
    # The model refuses a link without case_id; a caller that skips validation still gets 404.
    decision = DecisionIn.model_construct(
        kind=DecisionKind.LINK, reason="", confidence=None, case_id=None
    )
    with pytest.raises(NotFoundError, match="case not found"):
        record_decision(session, item_id, decision, actor=Role.HUMAN)


@pytest.mark.db
def test_an_agents_noise_is_no_repeat_of_another_flag(session: Session) -> None:
    item_id = seed_email(session)
    flag = DecisionIn(
        kind="flag", flag_kind="company_mismatch", classification="reply", reason="names differ"
    )
    record_decision(session, item_id, flag, actor=Role.HUMAN)
    with pytest.raises(ConflictError):
        record_decision(session, item_id, DecisionIn(kind="noise"), actor=Role.AGENT)


@pytest.mark.db
def test_another_flag_is_no_repeat_of_an_agents_noise(session: Session) -> None:
    item_id = seed_email(session)
    record_decision(session, item_id, DecisionIn(kind="noise"), actor=Role.AGENT)
    flag = DecisionIn(
        kind="flag", flag_kind="company_mismatch", classification="reply", reason="names differ"
    )
    with pytest.raises(ConflictError):
        record_decision(session, item_id, flag, actor=Role.HUMAN)


def test_a_flag_decision_cannot_take_the_agent_noise_kind() -> None:
    with pytest.raises(ValueError, match="kept for an agent's noise"):
        DecisionIn(kind="flag", flag_kind="agent_noise", classification="reply", reason="r")


@pytest.mark.db
def test_a_flag_cannot_take_the_agent_noise_kind(session: Session) -> None:
    item_id = seed_email(session)
    flag = FlagIn(inbound_item_id=item_id, kind="agent_noise", severity="hard", reason="r")
    with pytest.raises(ValidationFailed, match="kept for an agent's noise"):
        create_flag(session, flag, actor=Role.HUMAN)
