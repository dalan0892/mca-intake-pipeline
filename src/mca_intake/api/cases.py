"""Candidate cases for an email, cases by company name, and one case in detail.

A candidate is not a decision: a thread or a reference can lead to a case of another company,
so the agent confirms the company. The sender never makes a case a candidate.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime
from enum import IntEnum
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, select
from sqlalchemy.orm import Session, load_only

from mca_intake.api.deps import get_session
from mca_intake.db.models import (
    Case,
    CaseFlag,
    CaseThread,
    Document,
    InboundItemRecord,
    Outbox,
)
from mca_intake.domain import CLOSED_CASE_STATUSES, FlagSeverity

COMPANY_SEARCH_LIMIT = 50


class Match(IntEnum):
    """How an email leads to a case; a lower value is a stronger link."""

    OUR_EMAIL = 1
    REFERENCES = 2
    THREAD = 3


@dataclass(frozen=True, slots=True)
class CaseLink:
    """One way an email leads to one case."""

    case_id: uuid.UUID
    match: Match


@dataclass(frozen=True, slots=True)
class CaseFacts:
    """What ranking needs to know about a case."""

    case_id: uuid.UUID
    open: bool
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class RankedCase:
    """A candidate case with its strongest link."""

    case_id: uuid.UUID
    match: Match


def rank_candidates(links: list[CaseLink], facts: dict[uuid.UUID, CaseFacts]) -> list[RankedCase]:
    """One entry per case with its strongest link: stronger first, then open, then newer."""
    strongest: dict[uuid.UUID, Match] = {}
    for link in links:
        if link.case_id not in strongest or link.match < strongest[link.case_id]:
            strongest[link.case_id] = link.match

    def order(case_id: uuid.UUID) -> tuple[int, bool, float, str]:
        case = facts[case_id]
        return (strongest[case_id], not case.open, -case.updated_at.timestamp(), str(case_id))

    return [RankedCase(case_id=cid, match=strongest[cid]) for cid in sorted(strongest, key=order)]


def _referenced_ids(item: InboundItemRecord) -> list[str]:
    ids = [item.in_reply_to, *item.references]
    return list(dict.fromkeys(i for i in ids if i is not None and i != item.message_id))


def find_links(session: Session, item: InboundItemRecord) -> list[CaseLink]:
    """Every case the email's references or thread lead to."""
    links: list[CaseLink] = []
    referenced = _referenced_ids(item)
    if referenced:
        ours = session.scalars(
            select(Outbox.case_id).where(Outbox.message_id_header.in_(referenced))
        )
        links += [CaseLink(case_id, Match.OUR_EMAIL) for case_id in ours]
        theirs = session.scalars(
            select(InboundItemRecord.case_id).where(
                InboundItemRecord.message_id.in_(referenced),
                InboundItemRecord.case_id.is_not(None),
            )
        )
        links += [CaseLink(case_id, Match.REFERENCES) for case_id in theirs if case_id is not None]
    if item.thread_key is not None:
        threads = session.scalars(
            select(CaseThread.case_id).where(
                CaseThread.source == item.source, CaseThread.thread_key == item.thread_key
            )
        )
        links += [CaseLink(case_id, Match.THREAD) for case_id in threads]
    return links


def is_open(case_status: str) -> bool:
    """Whether an email can still be added to a case in this status."""
    return case_status not in CLOSED_CASE_STATUSES


def normalize_company(name: str) -> str:
    """Company name for comparison: case and runs of whitespace do not matter."""
    return " ".join(name.split()).lower()


class CaseOut(BaseModel):
    """A case as a lookup shows it."""

    case_id: uuid.UUID
    status: str
    open: bool
    company_name: str | None
    sender: str | None
    updated_at: datetime


class CandidateOut(CaseOut):
    """A candidate case and how the email leads to it."""

    match: str


def _case_out(case: Case) -> CaseOut:
    return CaseOut(
        case_id=case.id,
        status=case.status,
        open=is_open(case.status),
        company_name=case.company_name,
        sender=case.sender,
        updated_at=case.updated_at,
    )


class CaseThreadOut(BaseModel):
    """A thread of a case."""

    model_config = ConfigDict(from_attributes=True)

    source: str
    thread_key: str


class CaseEmailOut(BaseModel):
    """An email in a case, without its body, headers or attachments."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    sender: str
    subject: str
    received_at: datetime
    classification: str | None


class CaseDocumentOut(BaseModel):
    """A document of a case, without its storage location or extracted data."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    inbound_item_id: uuid.UUID | None
    filename: str
    content_type: str
    sha256: str
    doc_type: str | None
    created_at: datetime


class CaseFlagOut(BaseModel):
    """An open flag on a case."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    inbound_item_id: uuid.UUID | None
    kind: str
    severity: str
    reason: str
    created_by: str
    created_at: datetime


class CaseDetail(BaseModel):
    """A case with its threads, emails, documents and open flags."""

    case_id: uuid.UUID
    pack: str
    status: str
    open: bool
    source: str
    thread_key: str | None
    sender: str | None
    company_name: str | None
    created_at: datetime
    updated_at: datetime
    threads: list[CaseThreadOut]
    emails: list[CaseEmailOut]
    documents: list[CaseDocumentOut]
    flags: list[CaseFlagOut]


def order_flags(flags: list[CaseFlagOut]) -> list[CaseFlagOut]:
    """Hard flags before soft ones, each oldest first."""
    return sorted(flags, key=lambda f: (f.severity != FlagSeverity.HARD, f.created_at, f.id))


def load_case_detail(session: Session, case: Case) -> CaseDetail:
    """Everything a reviewer of the case needs; reads only."""
    threads = session.scalars(
        select(CaseThread)
        .where(CaseThread.case_id == case.id)
        .order_by(CaseThread.created_at, CaseThread.id)
    )
    emails = session.scalars(
        select(InboundItemRecord)
        .options(
            load_only(
                InboundItemRecord.sender,
                InboundItemRecord.subject,
                InboundItemRecord.received_at,
                InboundItemRecord.classification,
            )
        )
        .where(InboundItemRecord.case_id == case.id)
        .order_by(InboundItemRecord.received_at, InboundItemRecord.id)
    )
    documents = session.scalars(
        select(Document)
        .options(
            load_only(
                Document.inbound_item_id,
                Document.filename,
                Document.content_type,
                Document.sha256,
                Document.doc_type,
                Document.created_at,
            )
        )
        .where(Document.case_id == case.id)
        .order_by(Document.created_at, Document.id)
    )
    flags = session.scalars(
        select(CaseFlag).where(CaseFlag.case_id == case.id, CaseFlag.resolved_at.is_(None))
    )
    return CaseDetail(
        case_id=case.id,
        pack=case.pack,
        status=case.status,
        open=is_open(case.status),
        source=case.source,
        thread_key=case.thread_key,
        sender=case.sender,
        company_name=case.company_name,
        created_at=case.created_at,
        updated_at=case.updated_at,
        threads=[CaseThreadOut.model_validate(t) for t in threads],
        emails=[CaseEmailOut.model_validate(e) for e in emails],
        documents=[CaseDocumentOut.model_validate(d) for d in documents],
        flags=order_flags([CaseFlagOut.model_validate(f) for f in flags]),
    )


router = APIRouter(tags=["cases"])
SessionDep = Annotated[Session, Depends(get_session)]


@router.get("/inbound/{item_id}/candidates")
def get_candidates(item_id: uuid.UUID, session: SessionDep) -> list[CandidateOut]:
    """Candidate cases for a stored email, strongest link first; 404 when the email is unknown."""
    item = session.get(InboundItemRecord, item_id)
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="inbound item not found")
    links = find_links(session, item)
    case_ids = {link.case_id for link in links}
    cases = {case.id: case for case in session.scalars(select(Case).where(Case.id.in_(case_ids)))}
    facts = {
        case.id: CaseFacts(case.id, is_open(case.status), case.updated_at)
        for case in cases.values()
    }
    return [
        CandidateOut(**_case_out(cases[r.case_id]).model_dump(), match=r.match.name.lower())
        for r in rank_candidates(links, facts)
    ]


@router.get("/cases")
def get_cases_by_company(
    session: SessionDep, company: Annotated[str, Query(min_length=1, max_length=255)]
) -> list[CaseOut]:
    """Cases with the same company name, ignoring case and extra whitespace; newest first."""
    wanted = normalize_company(company)
    if not wanted:
        return []
    # Collapse every whitespace run (tabs, newlines too) to one space first, then trim it.
    stored = func.lower(func.btrim(func.regexp_replace(Case.company_name, r"\s+", " ", "g")))
    cases = session.scalars(
        select(Case)
        .where(stored == wanted)
        .order_by(Case.updated_at.desc(), Case.id)
        .limit(COMPANY_SEARCH_LIMIT)
    )
    return [_case_out(case) for case in cases]


@router.get("/cases/{case_id}")
def get_case(case_id: uuid.UUID, session: SessionDep) -> CaseDetail:
    """One case with its threads, emails, documents and open flags; 404 when unknown."""
    case = session.get(Case, case_id)
    if case is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="case not found")
    return load_case_detail(session, case)
