"""HTTP routes of decisions and flags: `POST /inbound/{id}/decision`, `POST /flags`.

The rules live in `mca_intake.services.decisions`; the models and functions tests use are
re-exported here, `record_decision` and `create_flag` with the author taken from the body
unless one is given. The author of a decision or a flag is the one the request body names.
"""

import uuid

from fastapi import APIRouter, Response, status

from mca_intake.api.deps import SessionDep
from mca_intake.domain import CONFIDENCE_THRESHOLD, Role
from mca_intake.services import decisions
from mca_intake.services.decisions import (
    DecisionIn,
    DecisionOut,
    FlagIn,
    FlagOut,
    StoredDecision,
    decision_input_problems,
    is_same_decision,
)

__all__ = [
    "CONFIDENCE_THRESHOLD",
    "DecisionIn",
    "DecisionOut",
    "FlagIn",
    "FlagOut",
    "StoredDecision",
    "create_flag",
    "decision_input_problems",
    "is_same_decision",
    "record_decision",
    "router",
]


def record_decision(
    session: SessionDep, item_id: uuid.UUID, decision: DecisionIn, *, actor: Role | None = None
) -> DecisionOut:
    """`services.decisions.record_decision`; the author defaults to the body's `decided_by`."""
    author = Role(decision.decided_by) if actor is None else actor
    return decisions.record_decision(session, item_id, decision, actor=author)


def create_flag(session: SessionDep, flag_in: FlagIn, *, actor: Role | None = None) -> FlagOut:
    """`services.decisions.create_flag`; the author defaults to the body's `created_by`."""
    author = flag_in.created_by if actor is None else actor
    return decisions.create_flag(session, flag_in, actor=author)


router = APIRouter(tags=["decisions"])


@router.post("/inbound/{item_id}/decision", status_code=status.HTTP_201_CREATED)
def post_decision(
    item_id: uuid.UUID, decision: DecisionIn, response: Response, session: SessionDep
) -> DecisionOut:
    """Record a decision about an email: 201 when applied, 200 when it repeats the stored one."""
    result = decisions.record_decision(session, item_id, decision, actor=Role(decision.decided_by))
    session.commit()
    if result.duplicate:
        response.status_code = status.HTTP_200_OK
    return result


@router.post("/flags", status_code=status.HTTP_201_CREATED)
def post_flag(flag_in: FlagIn, response: Response, session: SessionDep) -> FlagOut:
    """Raise a flag for a human: 201 when new, 200 when the same flag is already open."""
    result = decisions.create_flag(session, flag_in, actor=flag_in.created_by)
    session.commit()
    if result.duplicate:
        response.status_code = status.HTTP_200_OK
    return result
