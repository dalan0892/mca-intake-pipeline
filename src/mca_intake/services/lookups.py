"""Find an email or a case by id, with the row lock the caller asks for, or fail with 404."""

import uuid
from enum import StrEnum
from typing import Final, TypeVar

from sqlalchemy.orm import Session
from sqlalchemy.sql.selectable import ForUpdateParameter

from mca_intake.db.models import Case, InboundItemRecord
from mca_intake.errors import NotFoundError

ITEM_NOT_FOUND: Final = "inbound item not found"
CASE_NOT_FOUND: Final = "case not found"

_Row = TypeVar("_Row", InboundItemRecord, Case)


class RowLock(StrEnum):
    """The row lock a lookup takes until the transaction ends."""

    NONE = "none"
    """A plain read, no lock."""
    FOR_UPDATE = "for_update"
    """`FOR UPDATE`: the caller changes the row; other writers wait."""
    KEY_SHARE = "key_share"
    """`FOR KEY SHARE`: the caller only refers to the row, as a foreign key check would."""


def for_update_argument(lock: RowLock) -> ForUpdateParameter:
    """The `with_for_update` argument of `Session.get` that takes `lock`."""
    if lock == RowLock.FOR_UPDATE:
        return True
    if lock == RowLock.KEY_SHARE:
        return {"read": True, "key_share": True}
    return None


def _require(
    session: Session,
    model: type[_Row],
    row_id: uuid.UUID,
    message: str,
    lock: RowLock,
    refresh: bool,
) -> _Row:
    row = session.get(
        model, row_id, with_for_update=for_update_argument(lock), populate_existing=refresh
    )
    if row is None:
        raise NotFoundError(message)
    return row


def require_item(
    session: Session, item_id: uuid.UUID, *, lock: RowLock = RowLock.NONE, refresh: bool = False
) -> InboundItemRecord:
    """The stored email with this id, read under `lock`.

    `refresh` reloads the row from the database even if the session holds it already.

    Raises:
        NotFoundError: no email has this id.
    """
    return _require(session, InboundItemRecord, item_id, ITEM_NOT_FOUND, lock, refresh)


def require_case(
    session: Session, case_id: uuid.UUID, *, lock: RowLock = RowLock.NONE, refresh: bool = False
) -> Case:
    """The case with this id, read under `lock`.

    `refresh` reloads the row from the database even if the session holds it already.

    Raises:
        NotFoundError: no case has this id.
    """
    return _require(session, Case, case_id, CASE_NOT_FOUND, lock, refresh)
