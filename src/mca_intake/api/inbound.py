"""HTTP routes of inbound emails: `POST /inbound`, `GET /inbound/new`, `GET /inbound/{id}`.

The rules live in `mca_intake.services.inbound`; the models and functions tests use are
re-exported here.
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response, status

from mca_intake.api.auth import current_role, require_role
from mca_intake.api.deps import BlobStoreDep, SessionDep
from mca_intake.domain import Role
from mca_intake.services.inbound import (
    AttachmentIn,
    AttachmentOut,
    InboundIn,
    InboundOut,
    InboundStored,
    InboundSummary,
    StoreResult,
    get_inbound,
    list_new,
    store_inbound,
)

__all__ = [
    "AttachmentIn",
    "AttachmentOut",
    "InboundIn",
    "InboundOut",
    "InboundStored",
    "InboundSummary",
    "StoreResult",
    "router",
    "store_inbound",
]

router = APIRouter(prefix="/inbound", tags=["inbound"], dependencies=[Depends(current_role)])


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_role(Role.FILTER, Role.HUMAN, action="store emails"))],
)
def post_inbound(
    email: InboundIn, response: Response, session: SessionDep, blobs: BlobStoreDep
) -> InboundStored:
    """Store an email: 201 when new, 200 with `duplicate: true` when already stored.

    409 when its source key is taken by an email with another Message-ID; 422 when its
    `raw_sha256` names a file that is not stored; 503 when the file storage cannot be read.
    """
    result = store_inbound(session, email, blobs)
    session.commit()
    if result.duplicate:
        response.status_code = status.HTTP_200_OK
    return InboundStored(id=result.id, duplicate=result.duplicate)


@router.get("/new")
def get_new(
    session: SessionDep, limit: Annotated[int, Query(ge=1, le=500)] = 50
) -> list[InboundSummary]:
    """Emails that have no decision yet, oldest first."""
    return list_new(session, limit)


@router.get("/{item_id}")
def get_one(item_id: uuid.UUID, session: SessionDep) -> InboundOut:
    """One stored email with its attachments; 404 when unknown."""
    return get_inbound(session, item_id)
