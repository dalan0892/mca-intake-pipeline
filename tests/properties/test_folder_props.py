"""Properties of `parse_eml`: any file gives an item or `MalformedEmailError`, and an item fits
the intake API contract (`InboundIn`).

Known bugs are pinned as minimal examples marked `xfail(strict=True)`: they fail today and turn
red once fixed, so the fix removes the mark.
"""

import tempfile
from email import policy
from email.parser import BytesParser
from pathlib import Path

import pytest
from hypothesis import event, given
from hypothesis import strategies as st
from pydantic import ValidationError

from mca_intake.adapters.base import InboundItem
from mca_intake.adapters.folder import MalformedEmailError, parse_eml
from mca_intake.adapters.intake_api import inbound_payload
from mca_intake.api.inbound import InboundIn
from properties.emails import eml_bytes, well_formed_eml

FIX_P5B = "known bug (review-1 E1): the adapter output breaks the API contract; fix in P.5b"
FIX_P5B_CRASH = "bug found by P.7: parse_eml crashes outside MalformedEmailError; fix in P.5b"
FIX_P5B_STDLIB = (
    "bug found by P.7: the stdlib header parser of this Python raises IndexError on some "
    "malformed headers and parse_eml lets it escape; fix in P.5b"
)
FROM = b"From: a@b.example\r\n"


def stdlib_raises_index_error(raw: bytes) -> bool:
    """Whether this Python's own email parser fails with IndexError on the email's headers.

    Python 3.11 and 3.12 do on some malformed headers; 3.13 does not. The pinned tests are
    expected to fail exactly where the stdlib does, until `parse_eml` handles it.
    """
    message = BytesParser(policy=policy.default).parsebytes(raw)
    for name in dict.fromkeys(message):
        try:
            for value in message.get_all(name) or []:
                str(value)
        except IndexError:
            return True
        except ValueError:  # another known crash (encoded CR/LF), pinned in `CRASHES`
            continue
    return False


STDLIB_CRASHES = {
    "message_id_with_empty_local_part": FROM + b"Message-ID: <@0>\r\n\r\nhi",
    "empty_message_id_brackets": FROM + b"Message-ID: <>\r\n\r\nhi",
    "from_with_lone_bracket": b"From: <\r\n\r\nhi",
    "from_without_domain": b"From: 0@\r\n\r\nhi",
    "from_with_empty_encoded_word": b"From: =??Q??=\r\n\r\nhi",
}
# Contract failures of the known classes (review-1 E1), pinned by `CONTRACT_BUGS`.
KNOWN_CONTRACT_ERRORS = {
    ("message_id", "string_pattern_mismatch"),
    ("in_reply_to", "string_pattern_mismatch"),
    ("references", "string_pattern_mismatch"),
    ("external_id", "string_too_long"),
    ("message_id", "string_too_long"),
    ("thread_key", "string_too_long"),
    ("subject", "string_too_long"),
    ("sender", "string_too_long"),
    ("headers", "string_too_long"),
    ("headers", "too_long"),
    ("references", "too_long"),
    ("attachments", "too_long"),
    ("attachments", "string_too_long"),
    ("", "value_error"),  # NUL anywhere: the model validator
}


def parse(raw: bytes) -> InboundItem:
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "m.eml"
        path.write_bytes(raw)
        return parse_eml(path, source="folder")


def parse_path_or_none(path: Path, raw: bytes) -> InboundItem | None:
    """The item, or `None` for a refused email or a known stdlib crash on this very input.

    An `IndexError` passes only where this Python's own parser raises it on `raw` (pinned by
    `STDLIB_CRASHES`), so an unrelated `IndexError` still fails the property.
    """
    try:
        return parse_eml(path, source="folder")
    except MalformedEmailError:
        return None
    except IndexError:
        if stdlib_raises_index_error(raw):
            return None
        raise


def parse_or_none(raw: bytes) -> InboundItem | None:
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "m.eml"
        path.write_bytes(raw)
        return parse_path_or_none(path, raw)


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
        first = parse_path_or_none(path, raw)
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
def test_any_parsed_email_fits_the_intake_contract_but_for_known_bugs(raw: bytes) -> None:
    item = parse_or_none(raw)
    if item is None:
        return
    try:
        fits_contract(item)
    except ValidationError as err:
        found = {(str(e["loc"][0]) if e["loc"] else "", e["type"]) for e in err.errors()}
        event("known contract bug (E1)")
        assert found <= KNOWN_CONTRACT_ERRORS, found - KNOWN_CONTRACT_ERRORS


CONTRACT_BUGS = {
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


@pytest.mark.xfail(strict=True, raises=ValidationError, reason=FIX_P5B)
@pytest.mark.parametrize("raw", CONTRACT_BUGS.values(), ids=CONTRACT_BUGS.keys())
def test_known_contract_breaking_email_fits_the_intake_contract(raw: bytes) -> None:
    fits_contract(parse(raw))


CRASHES = {
    "date_past_year_9999_in_utc": (
        OverflowError,
        FROM + b"Date: Fri, 31 Dec 9999 23:00:00 -0500\r\n\r\nhi",
    ),
    "encoded_line_feed_in_from": (ValueError, b"From: =?utf-8?b?Cg==?=\r\n\r\nhi"),
    "encoded_line_feed_in_display_name": (
        ValueError,
        b"From: =?utf-8?q?a=0Ab?= <a@b.example>\r\n\r\nhi",
    ),
    "encoded_line_feed_in_to": (ValueError, FROM + b"To: =?utf-8?b?Cg==?=\r\n\r\nhi"),
}


CRASH_PARAMS = [
    pytest.param(raw, marks=pytest.mark.xfail(strict=True, raises=error, reason=FIX_P5B_CRASH))
    for error, raw in CRASHES.values()
]
CRASH_IDS = list(CRASHES)

for name, raw in STDLIB_CRASHES.items():
    CRASH_PARAMS.append(
        pytest.param(
            raw,
            marks=pytest.mark.xfail(
                stdlib_raises_index_error(raw),
                strict=True,
                raises=IndexError,
                reason=FIX_P5B_STDLIB,
            ),
        )
    )
    CRASH_IDS.append(name)


@pytest.mark.parametrize("raw", CRASH_PARAMS, ids=CRASH_IDS)
def test_known_crashing_email_gives_an_item_or_malformed_email_error(raw: bytes) -> None:
    try:
        parse(raw)
    except MalformedEmailError:
        return


@given(st.binary(max_size=300))
def test_random_bytes_give_an_item_or_malformed_email_error(raw: bytes) -> None:
    item = parse_or_none(raw)
    assert item is None or isinstance(item, InboundItem)
