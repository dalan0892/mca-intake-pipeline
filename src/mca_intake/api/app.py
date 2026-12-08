"""HTTP API: `/health` and the intake routers."""

import logging
from typing import Annotated

from fastapi import Depends, FastAPI, Request, Response, status
from fastapi.responses import JSONResponse
from sqlalchemy import Engine, text
from sqlalchemy.exc import SQLAlchemyError

from mca_intake import __version__
from mca_intake.api.blobs import router as blobs_router
from mca_intake.api.cases import router as cases_router
from mca_intake.api.decisions import router as decisions_router
from mca_intake.api.deps import request_session, rollback_request_session
from mca_intake.api.inbound import router as inbound_router
from mca_intake.db.session import get_engine
from mca_intake.errors import (
    ConflictError,
    ExternalIdConflictError,
    IntakeError,
    NotFoundError,
    PayloadTooLarge,
    StorageUnavailable,
    ValidationFailed,
)

logger = logging.getLogger(__name__)

# The HTTP status of each project exception a service raises; its message is the `detail`.
ERROR_STATUS: dict[type[IntakeError], int] = {
    NotFoundError: status.HTTP_404_NOT_FOUND,
    ConflictError: status.HTTP_409_CONFLICT,
    ExternalIdConflictError: status.HTTP_409_CONFLICT,
    ValidationFailed: 422,  # numeric: the named constant needs Starlette 0.48+
    PayloadTooLarge: 413,  # numeric: the named constant is renamed in Starlette 0.48+
    StorageUnavailable: status.HTTP_503_SERVICE_UNAVAILABLE,
}


def service_error(request: Request, exc: Exception) -> JSONResponse:
    """A service's error: the request's work is rolled back, the message becomes `detail`."""
    rollback_request_session(request)
    code = next(ERROR_STATUS[cls] for cls in type(exc).__mro__ if cls in ERROR_STATUS)
    return JSONResponse(status_code=code, content={"detail": str(exc)})


def create_app() -> FastAPI:
    """Build the FastAPI application; tests call it to get a fresh app."""
    # Every request keeps its session on `request.state`, whichever way a route asks for it,
    # so the service error handler can roll it back. A session connects only when used.
    app = FastAPI(
        title="MCA intake pipeline",
        version=__version__,
        dependencies=[Depends(request_session)],
    )

    @app.get("/health")
    def health(
        response: Response, engine: Annotated[Engine, Depends(get_engine)]
    ) -> dict[str, str]:
        """200 when the API and the database answer, 503 when the database does not."""
        try:
            with engine.connect() as conn:
                conn.execute(text("SELECT 1"))
        except SQLAlchemyError:
            # The exception text can contain the connection URL, so it is not logged.
            logger.warning("health check: database unavailable")
            response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
            return {"status": "error", "database": "unavailable", "version": __version__}
        return {"status": "ok", "database": "ok", "version": __version__}

    @app.exception_handler(SQLAlchemyError)
    def database_error(request: Request, exc: SQLAlchemyError) -> JSONResponse:
        """A database error answers 500 without its text, which can hold email content."""
        logger.error(
            "database error on %s %s: %s",
            request.method,
            request.url.path,
            type(exc).__name__,
        )
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"detail": "database error"},
        )

    for error in ERROR_STATUS:
        app.add_exception_handler(error, service_error)

    app.include_router(inbound_router)
    app.include_router(cases_router)
    app.include_router(decisions_router)
    app.include_router(blobs_router)
    return app


app = create_app()
