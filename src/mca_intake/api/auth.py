"""Who calls the API: a static key per role, sent as `Authorization: Bearer <key>`.

Every route but `/health` needs a key; the role of the key is the author of what the call
records. The key and the header are never logged, answered or put in an error.
"""

import hmac
import logging
from collections.abc import Callable
from typing import Annotated, Final

from fastapi import Depends, Header, HTTPException, Request, status
from pydantic import SecretStr

from mca_intake.config import Settings, get_settings
from mca_intake.domain import Role

logger = logging.getLogger(__name__)

MAX_AUTHORIZATION_LENGTH: Final = 1000
"""A longer `Authorization` header is refused without comparing it to any key."""

UNAUTHORIZED_DETAIL: Final = "missing or invalid API key"


def configured_keys(settings: Settings) -> list[tuple[Role, SecretStr]]:
    """The key of each role that has one in the settings."""
    keys = (
        (Role.FILTER, settings.api_key_filter),
        (Role.AGENT, settings.api_key_agent),
        (Role.HUMAN, settings.api_key_human),
    )
    return [(role, key) for role, key in keys if key is not None]


def bearer_token(authorization: str | None) -> str | None:
    """The token of a `Bearer` header; None when it is missing, too long or another scheme."""
    if authorization is None or len(authorization) > MAX_AUTHORIZATION_LENGTH:
        return None
    scheme, _, token = authorization.partition(" ")
    token = token.strip()
    if scheme.lower() != "bearer" or not token:
        return None
    return token


def role_of_token(token: str, keys: list[tuple[Role, SecretStr]]) -> Role | None:
    """The role whose key is `token`; every key is compared in constant time, none skipped."""
    given = token.encode("utf-8")
    found: Role | None = None
    for role, key in keys:
        if hmac.compare_digest(given, key.get_secret_value().encode("utf-8")):
            found = role
    return found


def current_role(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
    authorization: Annotated[str | None, Header()] = None,
) -> Role:
    """The role of the request's API key; 401 when the key is missing or unknown."""
    token = bearer_token(authorization)
    role = None if token is None else role_of_token(token, configured_keys(settings))
    if role is None:
        logger.warning("unauthorized: %s %s", request.method, request.url.path)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=UNAUTHORIZED_DETAIL,
            headers={"WWW-Authenticate": "Bearer"},
        )
    return role


RoleDep = Annotated[Role, Depends(current_role)]
"""The role parameter of a route: the role of the request's API key."""


def forbid(request: Request, role: Role, action: str) -> HTTPException:
    """Log a refused call and build its 403: `role <role> may not <action>`."""
    logger.warning("forbidden: %s %s role=%s", request.method, request.url.path, role.value)
    return HTTPException(
        status_code=status.HTTP_403_FORBIDDEN, detail=f"role {role.value} may not {action}"
    )


def require_role(*allowed: Role, action: str) -> Callable[[Request, Role], Role]:
    """A dependency that lets only the `allowed` roles through; others get 403 for `action`."""

    def dependency(request: Request, role: RoleDep) -> Role:
        if role not in allowed:
            raise forbid(request, role, action)
        return role

    return dependency
