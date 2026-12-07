"""HTTP routes of decisions and flags: `POST /inbound/{id}/decision`, `POST /flags`.

The rules live in `mca_intake.services.decisions`; the models and functions tests use are
re-exported here. The author of a decision or a flag is the role of the request's API key.
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response, status

from mca_intake.api.auth import RoleDep, current_role, forbid, require_role
from mca_intake.api.deps import SessionDep
from mca_intake.domain import CONFIDENCE_THRESHOLD, DecisionKind, Role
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
    "decision_input_problems",
    "is_same_decision",
    "router",
]

# The filter decides only noise; every other decision needs the agent or a human.
FILTER_DECISIONS = frozenset({DecisionKind.NOISE})

router = APIRouter(tags=["decisions"], dependencies=[Depends(current_role)])


@router.post("/inbound/{item_id}/decision", status_code=status.HTTP_201_CREATED)
def post_decision(
    item_id: uuid.UUID,
    decision: DecisionIn,
    request: Request,
    response: Response,
    session: SessionDep,
    role: RoleDep,
) -> DecisionOut:
    """Record a decision about an email: 201 when applied, 200 when it repeats the stored one."""
    if role == Role.FILTER and decision.kind not in FILTER_DECISIONS:
        raise forbid(request, role, f"record a {decision.kind.value} decision")
    result = decisions.record_decision(session, item_id, decision, actor=role)
    session.commit()
    if result.duplicate:
        response.status_code = status.HTTP_200_OK
    return result


@router.post("/flags", status_code=status.HTTP_201_CREATED)
def post_flag(
    flag_in: FlagIn,
    response: Response,
    session: SessionDep,
    role: Annotated[Role, Depends(require_role(Role.AGENT, Role.HUMAN, action="raise flags"))],
) -> FlagOut:
    """Raise a flag for a human: 201 when new, 200 when the same flag is already open."""
    result = decisions.create_flag(session, flag_in, actor=role)
    session.commit()
    if result.duplicate:
        response.status_code = status.HTTP_200_OK
    return result
