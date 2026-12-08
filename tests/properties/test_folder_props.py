"""Properties of `parse_eml`: any file gives an item or `MalformedEmailError`, and an item fits
the intake API contract (`InboundIn`).

Minimal examples of edge-case emails (contract breakers, headers the stdlib parser cannot
read) are plain parametrized tests next to the properties.
"""

import tempfile
from pathlib import Path

from hypothesis import given

from mca_intake.adapters.base import InboundItem
from mca_intake.adapters.folder import MalformedEmailError, parse_eml
from mca_intake.adapters.intake_api import inbound_payload
from mca_intake.api.inbound import InboundIn
from properties.emails import eml_bytes, well_formed_eml


def parse(raw: bytes) -> InboundItem:
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "m.eml"
        path.write_bytes(raw)
        return parse_eml(path, source="folder")


def parse_path_or_none(path: Path) -> InboundItem | None:
    """The item, or `None` for a file `parse_eml` refuses with `MalformedEmailError`."""
    try:
        return parse_eml(path, source="folder")
    except MalformedEmailError:
        return None


def parse_or_none(raw: bytes) -> InboundItem | None:
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "m.eml"
        path.write_bytes(raw)
        return parse_path_or_none(path)


def fits_contract(item: InboundItem) -> None:
    """Raise `ValidationError` when `POST /inbound` would answer 422."""
    InboundIn.model_validate(inbound_payload(item))


@given(eml_bytes())
def test_parse_eml_gives_an_item_or_malformed_email_error(raw: bytes) -> None:
    item = parse_or_none(raw)
    assert item is None or isinstance(item, InboundItem)


@given(eml_bytes())
def test_parse_eml_is_deterministic(raw: bytes) -> None:
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "m.eml"
        path.write_bytes(raw)
        first = parse_path_or_none(path)
        if first is None:
            return
        assert parse_eml(path, source="folder") == first


@given(eml_bytes())
def test_parse_eml_ids_and_thread_key_are_consistent(raw: bytes) -> None:
    item = parse_or_none(raw)
    if item is None:
        return
    if item.message_id is None:
        assert item.external_id.startswith("sha256:")
    else:
        assert item.external_id == item.message_id
    for own_id in (item.message_id, item.in_reply_to, *item.references):
        assert own_id is None or (own_id.startswith("<") and own_id.endswith(">"))
    expected_thread = item.references[0] if item.references else None
    assert item.thread_key == (expected_thread or item.in_reply_to or item.external_id)
    assert len(set(item.references)) == len(item.references)
    assert item.received_at.utcoffset() is not None
    assert item.part_types, "the email itself is the first part"


@given(well_formed_eml())
def test_well_formed_email_fits_the_intake_contract(raw: bytes) -> None:
    fits_contract(parse(raw))


@given(eml_bytes())
def test_any_parsed_email_fits_the_intake_contract(raw: bytes) -> None:
    item = parse_or_none(raw)
    if item is not None:
        fits_contract(item)
