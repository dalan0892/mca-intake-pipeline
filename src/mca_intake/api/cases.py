"""HTTP routes of case lookups: `GET /inbound/{id}/candidates`, `GET /cases`, `GET /cases/{id}`.

The rules live in `mca_intake.services.cases`; the models and functions tests use are
re-exported here.
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query

from mca_intake.api.auth import current_role
from mca_intake.api.deps import SessionDep
from mca_intake.services.cases import (
    CandidateOut,
    CaseDetail,
    CaseFacts,
    CaseFlagOut,
    CaseLink,
    CaseOut,
    Match,
    RankedCase,
    find_candidates,
    find_cases_by_company,
    get_case_detail,
    is_open,
    normalize_company,
    order_flags,
    rank_candidates,
)

__all__ = [
    "CandidateOut",
    "CaseDetail",
    "CaseFacts",
    "CaseFlagOut",
    "CaseLink",
    "CaseOut",
    "Match",
    "RankedCase",
    "is_open",
    "normalize_company",
    "order_flags",
    "rank_candidates",
    "router",
]

router = APIRouter(tags=["cases"], dependencies=[Depends(current_role)])


@router.get("/inbound/{item_id}/candidates")
def get_candidates(item_id: uuid.UUID, session: SessionDep) -> list[CandidateOut]:
    """Candidate cases for a stored email, strongest link first; 404 when the email is unknown."""
    return find_candidates(session, item_id)


@router.get("/cases")
def get_cases_by_company(
    session: SessionDep, company: Annotated[str, Query(min_length=1, max_length=255)]
) -> list[CaseOut]:
    """Cases with the same company name, ignoring case and extra whitespace; newest first."""
    return find_cases_by_company(session, company)


@router.get("/cases/{case_id}")
def get_case(case_id: uuid.UUID, session: SessionDep) -> CaseDetail:
    """One case with its threads, emails, documents and open flags; 404 when unknown."""
    return get_case_detail(session, case_id)
