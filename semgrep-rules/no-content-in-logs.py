import logging

from fastapi import HTTPException
from fastapi.responses import JSONResponse

logger = logging.getLogger(__name__)


def examples(item, settings, err, body, case_id):
    # ruleid: no-content-in-logs
    logger.info("email %s", item.subject)
    # ruleid: no-content-in-logs
    logger.warning(f"body: {item.body}")
    # ruleid: no-content-in-logs
    logging.error("reason %s", item.reason)
    # ruleid: no-content-in-logs
    logger.info("connecting to %s", settings.database_url)
    # ruleid: no-content-in-logs
    logger.debug("got %s", body)
    # ruleid: no-content-in-logs
    logger.info("key %s", settings.anthropic_api_key.get_secret_value())
    # ruleid: no-content-in-errors
    raise ValueError(f"bad email: {item.headers}")
    # ruleid: no-content-in-errors
    raise ValueError(f"invalid attachment: {item.content}")
    # ruleid: no-content-in-errors
    raise HTTPException(status_code=422, detail=item.reason)
    # ruleid: no-content-in-logs
    logger.info("email", body=item.body)
    # ruleid: no-content-in-logs
    logger.info("email", extra={"subject": item.subject})
    # ruleid: no-content-in-logs
    logger.warning("email", extra={"text": body})
    # ok: no-content-in-logs
    logger.info("email", extra={"inbound_item_id": item.id})
    # ok: no-content-in-logs
    logger.info("filter outcome=%s inbound_item_id=%s", item.outcome, item.id)
    # ok: no-content-in-logs
    logger.error("database error: %s", type(err).__name__)
    # ruleid: no-content-in-errors
    JSONResponse(status_code=422, content={"detail": body})
    # ok: no-content-in-errors
    JSONResponse(status_code=500, content={"detail": "database error"})
    # ok: no-content-in-errors
    raise HTTPException(status_code=404, detail="inbound item not found")
    # ok: no-content-in-logs
    logger.info("case %s", case_id)
