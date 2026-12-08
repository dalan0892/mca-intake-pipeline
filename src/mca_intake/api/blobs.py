"""HTTP routes of stored files: `PUT /blobs/{sha256}`, `GET /blobs/{sha256}`.

A file is addressed by the sha256 of its bytes; the rules live in `mca_intake.services.blobs`.
The body of a PUT is the raw bytes. It is refused with 413 when its `Content-Length` or the
bytes actually sent exceed `BLOB_MAX_BYTES`; the bytes are read only up to that limit.
"""

from typing import Annotated, Final

from fastapi import APIRouter, Depends, Path, Request, Response, status
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from mca_intake.api.auth import current_role, require_role
from mca_intake.api.deps import BlobStoreDep
from mca_intake.config import Settings, get_settings
from mca_intake.domain import Role
from mca_intake.errors import PayloadTooLarge

OCTET_STREAM: Final = "application/octet-stream"

router = APIRouter(prefix="/blobs", tags=["blobs"], dependencies=[Depends(current_role)])

Sha256Path = Annotated[str, Path(pattern=r"^[0-9a-f]{64}$")]


class BlobStored(BaseModel):
    """Result of storing a file: its hash, and whether it was written now."""

    sha256: str
    created: bool


def _too_large(limit: int) -> PayloadTooLarge:
    return PayloadTooLarge(f"body is larger than {limit} bytes")


def _declared_length(request: Request) -> int | None:
    """The `Content-Length` of the request, or None when it is missing or not a number."""
    value = request.headers.get("content-length")
    if value is None or not value.isdigit():
        return None
    return int(value)


async def _body_within(request: Request, limit: int) -> bytes:
    """The request body, read only up to `limit` bytes.

    Raises:
        PayloadTooLarge: the declared or the actual body is longer than `limit`.
    """
    declared = _declared_length(request)
    if declared is not None and declared > limit:
        raise _too_large(limit)
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > limit:
            raise _too_large(limit)
    return bytes(body)


@router.put(
    "/{sha256}",
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_role(Role.FILTER, action="store files"))],
)
async def put_blob(
    sha256: Sha256Path,
    request: Request,
    response: Response,
    store: BlobStoreDep,
    settings: Annotated[Settings, Depends(get_settings)],
) -> BlobStored:
    """Store a file under its sha256: 201 when new, 200 when already stored.

    422 when the bytes do not have this sha256, 413 when they exceed the size limit.
    """
    data = await _body_within(request, settings.blob_max_bytes)
    created = await run_in_threadpool(store.put, sha256, data)
    if not created:
        response.status_code = status.HTTP_200_OK
    return BlobStored(sha256=sha256, created=created)


@router.get(
    "/{sha256}",
    response_class=Response,
    responses={200: {"content": {OCTET_STREAM: {}}}},
    dependencies=[Depends(require_role(Role.AGENT, Role.HUMAN, action="read files"))],
)
def get_blob(sha256: Sha256Path, store: BlobStoreDep) -> Response:
    """The bytes of a stored file; 404 when no file has this sha256."""
    return Response(content=store.read(sha256), media_type=OCTET_STREAM)
