"""Implementer's own checks of finding an email or a case by id and of the NUL check."""

import uuid

import pytest
from sqlalchemy.orm import Session
from sqlalchemy.sql.selectable import ForUpdateParameter

from factories import seed_case, seed_email
from mca_intake.errors import NotFoundError
from mca_intake.services.lookups import (
    RowLock,
    for_update_argument,
    require_case,
    require_item,
)
from mca_intake.services.nul import contains_nul


@pytest.mark.parametrize(
    ("lock", "expected"),
    [
        (RowLock.NONE, None),
        (RowLock.FOR_UPDATE, True),
        (RowLock.KEY_SHARE, {"read": True, "key_share": True}),
    ],
)
def test_each_row_lock_maps_to_its_with_for_update_argument(
    lock: RowLock, expected: ForUpdateParameter
) -> None:
    assert for_update_argument(lock) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("a\x00b", True),
        ("plain", False),
        ({"key": ["x", ("y", "z\x00")]}, True),
        ({"key\x00": "value"}, False),
        ([1, None, "text"], False),
    ],
)
def test_contains_nul_looks_into_strings_inside_dict_values_lists_and_tuples(
    value: object, *, expected: bool
) -> None:
    assert contains_nul(value) is expected


@pytest.mark.db
@pytest.mark.parametrize("lock", list(RowLock))
def test_require_item_returns_the_stored_email_under_any_lock(
    session: Session, lock: RowLock
) -> None:
    item_id = seed_email(session)
    assert require_item(session, item_id, lock=lock, refresh=True).id == item_id


@pytest.mark.db
@pytest.mark.parametrize("lock", list(RowLock))
def test_require_case_returns_the_case_under_any_lock(session: Session, lock: RowLock) -> None:
    case_id = seed_case(session)
    assert require_case(session, case_id, lock=lock).id == case_id


@pytest.mark.db
def test_require_item_of_an_unknown_id_is_not_found(session: Session) -> None:
    with pytest.raises(NotFoundError, match=r"^inbound item not found$"):
        require_item(session, uuid.uuid4())


@pytest.mark.db
def test_require_case_of_an_unknown_id_is_not_found(session: Session) -> None:
    with pytest.raises(NotFoundError, match=r"^case not found$"):
        require_case(session, uuid.uuid4(), lock=RowLock.FOR_UPDATE)
