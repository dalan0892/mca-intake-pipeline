"""Implementer's own checks of the author (`actor`) of decisions and flags in the services."""

import re
import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from factories import seed_case, seed_email
from mca_intake.db.models import CaseFlag, Event, InboundItemRecord
from mca_intake.domain import DecisionKind, EventType, Role
from mca_intake.errors import ConflictError, NotFoundError, ValidationFailed
from mca_intake.services.decisions import (
    DecisionIn,
    FlagIn,
    confidence_problem,
    create_flag,
    record_decision,
)


def events_of(session: Session, item_id: uuid.UUID) -> list[Event]:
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
def test_an_agent_below_the_threshold_is_refused_whatever_the_body_says(session: Session) -> None:
    item_id = seed_email(session)
    decision = DecisionIn(kind="new_case", company="Acme", confidence=0.5)
    with pytest.raises(
        ValidationFailed, match=re.escape("an agent's new_case needs confidence >= 0.8")
    ):
        record_decision(session, item_id, decision, actor=Role.AGENT)
    item = session.get(InboundItemRecord, item_id)
    assert item is not None
    assert item.decision is None
    assert events_of(session, item_id) == []


@pytest.mark.db
def test_the_event_names_the_actor_not_the_body(session: Session) -> None:
    item_id = seed_email(session)
    case_id = seed_case(session)
    decision = DecisionIn(kind="link", case_id=case_id, confidence=0.95)
    record_decision(session, item_id, decision, actor=Role.AGENT)
    (event,) = events_of(session, item_id)
    assert event.type == EventType.CASE_LINKED
    assert event.payload["decided_by"] == "agent"


@pytest.mark.db
def test_a_flag_decision_names_the_actor_on_the_flag_and_the_event(session: Session) -> None:
    item_id = seed_email(session)
    decision = DecisionIn(kind="flag", flag_kind="company_mismatch", classification="reply")
    result = record_decision(session, item_id, decision, actor=Role.AGENT)
    flag = session.get(CaseFlag, result.flag_id)
    assert flag is not None
    assert flag.created_by == "agent"
    (event,) = events_of(session, item_id)
    assert event.payload["decided_by"] == "agent"


@pytest.mark.db
def test_create_flag_names_the_actor(session: Session) -> None:
    item_id = seed_email(session)
    flag_in = FlagIn(inbound_item_id=item_id, kind="missing_statement", severity="soft")
    result = create_flag(session, flag_in, actor=Role.AGENT)
    assert result.created_by == "agent"
    (event,) = events_of(session, item_id)
    assert event.type == EventType.FLAG_RAISED
    assert event.payload["created_by"] == "agent"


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


@pytest.mark.db
def test_an_agents_noise_again_is_a_repeat(session: Session) -> None:
    item_id = seed_email(session)
    first = record_decision(session, item_id, DecisionIn(kind="noise"), actor=Role.AGENT)
    again = record_decision(session, item_id, DecisionIn(kind="noise"), actor=Role.AGENT)
    assert (again.duplicate, again.flag_id) == (True, first.flag_id)


def test_a_flag_decision_cannot_take_the_agent_noise_kind() -> None:
    with pytest.raises(ValueError, match="kept for an agent's noise"):
        DecisionIn(kind="flag", flag_kind="agent_noise", classification="reply", reason="r")


@pytest.mark.db
def test_a_flag_cannot_take_the_agent_noise_kind(session: Session) -> None:
    item_id = seed_email(session)
    flag = FlagIn(inbound_item_id=item_id, kind="agent_noise", severity="hard", reason="r")
    with pytest.raises(ValidationFailed, match="kept for an agent's noise"):
        create_flag(session, flag, actor=Role.HUMAN)
