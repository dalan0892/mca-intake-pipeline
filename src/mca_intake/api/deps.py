"""FastAPI dependencies shared by the routers."""

from collections.abc import Iterator
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from mca_intake.config import Settings, get_settings
from mca_intake.db.session import get_engine
from mca_intake.services.blobs import BlobStore


def get_session(engine: Annotated[Engine, Depends(get_engine)]) -> Iterator[Session]:
    """One session per request; work that is not committed is rolled back."""
    with Session(engine, expire_on_commit=False) as session:
        yield session


def request_session(request: Request, session: Annotated[Session, Depends(get_session)]) -> Session:
    """The request's session, kept on the request so an error handler can roll it back."""
    request.state.session = session
    return session


def rollback_request_session(request: Request) -> None:
    """Roll back the session of the request, if it has one; errors of a service call this."""
    session = getattr(request.state, "session", None)
    if isinstance(session, Session):
        session.rollback()


SessionDep = Annotated[Session, Depends(request_session)]
"""The session parameter of a route."""


def get_blob_store(settings: Annotated[Settings, Depends(get_settings)]) -> BlobStore:
    """The file storage of raw emails and attachments, in the folder `BLOB_DIR`."""
    return BlobStore(settings.blob_dir)


BlobStoreDep = Annotated[BlobStore, Depends(get_blob_store)]
"""The file storage parameter of a route."""
