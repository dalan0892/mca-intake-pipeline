"""Properties of `parse_eml`: any file gives an item or `MalformedEmailError`, and an item fits
the intake API contract (`InboundIn`).

Minimal examples of edge-case emails (contract breakers, headers the stdlib parser cannot
read) are plain parametrized tests next to the properties.
"""

import tempfile
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from mca_intake.adapters.base import InboundItem
from mca_intake.adapters.folder import MalformedEmailError, parse_eml
from mca_intake.adapters.intake_api import inbound_payload
from mca_intake.api.inbound import InboundIn
from properties.emails import eml_bytes, well_formed_eml

FROM = b"From: a@b.example\r\n"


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


def attachments(count: int) -> bytes:
    parts = b"".join(
        b"--zz\r\nContent-Type: application/pdf\r\n"
        b"Content-Disposition: attachment; filename=f%d.pdf\r\n\r\nx\r\n" % n
        for n in range(count)
    )
    return b"Content-Type: multipart/mixed; boundary=zz\r\n\r\n" + parts + b"--zz--\r\n"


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


# Minimal emails at the edges of the contract (bad ids, NUL, every length limit): each fits it.
CONTRACT_BREAKERS = {
    "message_id_without_closing_bracket": FROM + b"Message-ID: <abc\r\n\r\nhi",
    "message_id_without_opening_bracket": FROM + b"Message-ID: abc>\r\n\r\nhi",
    "empty_in_reply_to_brackets": FROM + b"In-Reply-To: <>\r\n\r\nhi",
    "message_id_with_comment": FROM + b"Message-ID: <a(b)@x.example>\r\n\r\nhi",
    "message_id_with_colon": FROM + b"Message-ID: <a:b@x.example>\r\n\r\nhi",
    "message_id_over_998_bytes": FROM + b"Message-ID: <" + b"a" * 1000 + b"@x>\r\n\r\nhi",
    "nul_in_body": FROM + b"\r\nhi\x00there",
    "nul_in_encoded_header": b"From: =?utf-8?b?AA==?= <a@b.example>\r\n\r\nhi",
    "subject_over_10000": FROM + b"Subject: " + b"s" * 10_001 + b"\r\n\r\nhi",
    "sender_over_320": b"From: " + b"a" * 400 + b"@b.example\r\n\r\nhi",
    "header_name_over_255": FROM + b"X-" + b"n" * 300 + b": v\r\n\r\nhi",
    "header_value_over_100000": FROM + b"X-Long: " + b"v" * 100_001 + b"\r\n\r\nhi",
    "more_than_1000_headers": FROM + b"X-H: v\r\n" * 1001 + b"\r\nhi",
    "more_than_500_references": FROM
    + b"References: "
    + b" ".join(b"<r%d@x>" % n for n in range(501))
    + b"\r\n\r\nhi",
    "more_than_200_attachments": FROM + attachments(201),
    "attachment_filename_over_255": FROM
    + b"Content-Type: application/pdf\r\n"
    + b'Content-Disposition: attachment; filename="'
    + b"f" * 300
    + b'.pdf"\r\n\r\nx',
}


@pytest.mark.parametrize("raw", CONTRACT_BREAKERS.values(), ids=CONTRACT_BREAKERS.keys())
def test_edge_case_email_fits_the_intake_contract(raw: bytes) -> None:
    fits_contract(parse(raw))


# Minimal emails whose headers make the stdlib parser raise: each gives an item or
# `MalformedEmailError`, and an item fits the contract.
CRASHERS = {
    "date_past_year_9999_in_utc": FROM + b"Date: Fri, 31 Dec 9999 23:00:00 -0500\r\n\r\nhi",
    "encoded_line_feed_in_from": b"From: =?utf-8?b?Cg==?=\r\n\r\nhi",
    "encoded_line_feed_in_display_name": b"From: =?utf-8?q?a=0Ab?= <a@b.example>\r\n\r\nhi",
    "encoded_line_feed_in_to": FROM + b"To: =?utf-8?b?Cg==?=\r\n\r\nhi",
    "message_id_with_empty_local_part": FROM + b"Message-ID: <@0>\r\n\r\nhi",
    "empty_message_id_brackets": FROM + b"Message-ID: <>\r\n\r\nhi",
    "from_with_lone_bracket": b"From: <\r\n\r\nhi",
    "from_without_domain": b"From: 0@\r\n\r\nhi",
    "from_with_empty_encoded_word": b"From: =??Q??=\r\n\r\nhi",
}


@pytest.mark.parametrize("raw", CRASHERS.values(), ids=CRASHERS.keys())
def test_header_the_stdlib_cannot_parse_gives_an_item_or_malformed_email_error(
    raw: bytes,
) -> None:
    item = parse_or_none(raw)
    assert item is None or isinstance(item, InboundItem)
    if item is not None:
        fits_contract(item)


@given(st.binary(max_size=300))
def test_random_bytes_give_an_item_or_malformed_email_error(raw: bytes) -> None:
    item = parse_or_none(raw)
    assert item is None or isinstance(item, InboundItem)
