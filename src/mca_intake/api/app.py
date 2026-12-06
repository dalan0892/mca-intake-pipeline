"""HTTP API: `/health` and the intake routers."""

import logging
from typing import Annotated

from fastapi import Depends, FastAPI, Request, Response, status
from fastapi.responses import JSONResponse
from sqlalchemy import Engine, text
from sqlalchemy.exc import SQLAlchemyError

from mca_intake import __version__
from mca_intake.api.cases import router as cases_router
from mca_intake.api.decisions import router as decisions_router
from mca_intake.api.inbound import router as inbound_router
from mca_intake.db.session import get_engine

logger = logging.getLogger(__name__)


def create_app() -> FastAPI:
    """Build the FastAPI application; tests call it to get a fresh app."""
    app = FastAPI(title="MCA intake pipeline", version=__version__)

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

    app.include_router(inbound_router)
    app.include_router(cases_router)
    app.include_router(decisions_router)
    return app


app = create_app()
