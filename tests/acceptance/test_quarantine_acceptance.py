"""Acceptance tests: quarantine. One bad email never stops the intake; a copy never hides one.

Each test names the rule of the step's contract it checks (rule1-rule13) in its name. The
names this step adds (`ApiRejected`, `ApiUnavailable`, `SourceReject`, `TransientError`,
`PermanentError`) are looked up when a test runs, so only the tests that need them fail
without them.

`parse_eml` and `FolderSource` run on files in a temporary folder. `run_filter` runs against
the real API on the test database through `IntakeApiClient(TestClient(app))` with the filter's
key; status codes the real API cannot give (5xx, 429, network errors, 400/401/403/404/405)
come from `httpx.MockTransport`, alone or in front of the real API.
"""

import base64
import dataclasses
import hashlib
import importlib
import json
import logging
import os
import uuid
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from factories import API_KEYS, FIXTURES, ListSource, bearer, seed_case, seed_email
from factories import email as inbound_body
from mca_intake.adapters.base import InboundItem
from mca_intake.adapters.folder import FolderSource, MalformedEmailError, parse_eml
from mca_intake.adapters.intake_api import (
    IntakeApiClient,
    IntakeApiError,
    inbound_payload,
)
from mca_intake.api.inbound import InboundIn
from mca_intake.core.filter import FilterResult, run_filter
from mca_intake.db.models import Case, CaseFlag, Event, InboundItemRecord
from mca_intake.domain import Role
from mca_intake.errors import IntakeError

FROM = b"From: a@b.example\r\n"
T0 = datetime(2026, 12, 1, 15, 0, tzinfo=UTC)
FILE_TIME = datetime(2026, 12, 2, 9, 5, 44, tzinfo=UTC)
CASE_THREAD = "<case-thread@x.example>"


# --- names this step adds -------------------------------------------------------------------


def _new(module: str, name: str) -> Any:
    """A name of the step's contract, looked up at use time."""
    return getattr(importlib.import_module(module), name)


def api_rejected() -> type[Exception]:
    error: type[Exception] = _new("mca_intake.adapters.intake_api", "ApiRejected")
    return error


def api_unavailable() -> type[Exception]:
    error: type[Exception] = _new("mca_intake.adapters.intake_api", "ApiUnavailable")
    return error


def transient_error() -> type[Exception]:
    error: type[Exception] = _new("mca_intake.errors", "TransientError")
    return error


def permanent_error() -> type[Exception]:
    error: type[Exception] = _new("mca_intake.errors", "PermanentError")
    return error


def source_reject(external_id: str, reason: str = "malformed_email") -> Any:
    reject = _new("mca_intake.adapters.base", "SourceReject")
    return reject(source="folder", external_id=external_id, reason=reason)


# --- parsing helpers ------------------------------------------------------------------------


def write(folder: Path, name: str, raw: bytes, *, mtime: datetime = FILE_TIME) -> Path:
    path = folder / name
    path.write_bytes(raw)
    os.utime(path, (mtime.timestamp(), mtime.timestamp()))
    return path


def parse(tmp_path: Path, raw: bytes) -> InboundItem:
    return parse_eml(write(tmp_path, "m.eml", raw), source="folder")


def fits_contract(item: InboundItem) -> None:
    """Raise `ValidationError` when `POST /inbound` would answer 422."""
    InboundIn.model_validate(inbound_payload(item))


def texts(item: InboundItem) -> list[str]:
    """Every text value of the item: fields, header names and values, attachment fields."""
    values = [item.source, item.external_id, item.sender, item.body, item.subject]
    values += [v for v in (item.thread_key, item.message_id, item.in_reply_to) if v is not None]
    values += list(item.references)
    values += [part for header in item.headers for part in header]
    values += [text for a in item.attachments for text in (a.filename, a.content_type)]
    return values


def encoded(text: bytes) -> bytes:
    return b"=?utf-8?b?" + base64.b64encode(text) + b"?="


def attachments(count: int) -> bytes:
    parts = b"".join(
        b"--zz\r\nContent-Type: application/pdf\r\n"
        b"Content-Disposition: attachment; filename=f%d.pdf\r\n\r\nx\r\n" % n
        for n in range(count)
    )
    return b"Content-Type: multipart/mixed; boundary=zz\r\n\r\n" + parts + b"--zz--\r\n"


def one_attachment(disposition: bytes, content_type: bytes = b"application/pdf") -> bytes:
    return (
        FROM
        + b"Content-Type: "
        + content_type
        + b"\r\nContent-Disposition: attachment; "
        + disposition
        + b"\r\n\r\nx"
    )


# --- rule 1: parse_eml never raises anything but MalformedEmailError ------------------------

HOSTILE = {
    "date_past_year_9999_in_utc": FROM + b"Date: Fri, 31 Dec 9999 23:00:00 -0500\r\n\r\nhi",
    "date_far_past_9999_in_utc": FROM + b"Date: Fri, 31 Dec 9999 23:59:59 -1400\r\n\r\nhi",
    "encoded_line_feed_in_from": b"From: =?utf-8?b?Cg==?=\r\n\r\nhi",
    "encoded_line_feed_in_display_name": b"From: =?utf-8?q?a=0Ab?= <a@b.example>\r\n\r\nhi",
    "encoded_line_feed_in_to": FROM + b"To: =?utf-8?b?Cg==?=\r\n\r\nhi",
    "encoded_carriage_return_in_cc": FROM + b"Cc: =?utf-8?b?DQ==?=\r\n\r\nhi",
    "encoded_line_feed_in_reply_to": FROM + b"Reply-To: =?utf-8?q?x=0A?= <r@b.example>\r\n\r\nhi",
    "message_id_with_empty_local_part": FROM + b"Message-ID: <@0>\r\n\r\nhi",
    "empty_message_id_brackets": FROM + b"Message-ID: <>\r\n\r\nhi",
    "from_with_lone_bracket": b"From: <\r\n\r\nhi",
    "from_without_domain": b"From: 0@\r\n\r\nhi",
    "from_with_empty_encoded_word": b"From: =??Q??=\r\n\r\nhi",
    "nul_in_header_value": FROM + b"X-Note: a\x00b\r\n\r\nhi",
    "encoded_nul_in_from": b"From: =?utf-8?b?AA==?= <a@b.example>\r\n\r\nhi",
    "unreadable_to_with_a_byte_outside_utf8": FROM + b"To: =?x?B?000000//DQ\x80?=\r\n\r\nhi",
}


@pytest.mark.parametrize("raw", [b"", b"just some bytes, no header lines\n"])
def test_rule1_file_without_headers_is_malformed_email_error(tmp_path: Path, raw: bytes) -> None:
    with pytest.raises(MalformedEmailError):
        parse(tmp_path, raw)


@pytest.mark.parametrize(
    "raw",
    [b"From: =?utf-8?b?Cg==?=\r\n\r\nhi", b"From: =?utf-8?q?a=0Ab?= <a@b.example>\r\n\r\nhi"],
    ids=["encoded_line_feed_in_from", "encoded_line_feed_in_display_name"],
)
def test_rule1_from_the_stdlib_cannot_read_gives_an_empty_sender_and_its_raw_value(
    tmp_path: Path, raw: bytes
) -> None:
    item = parse(tmp_path, raw)

    raw_value = raw.split(b"\r\n", 1)[0].removeprefix(b"From: ").decode()
    assert item.sender == ""
    assert ("From", raw_value) in item.headers


def test_rule1_to_the_stdlib_cannot_read_keeps_its_raw_value(tmp_path: Path) -> None:
    item = parse(tmp_path, FROM + b"To: =?utf-8?b?Cg==?=\r\n\r\nhi")

    assert item.sender == "a@b.example"
    assert ("To", "=?utf-8?b?Cg==?=") in item.headers


# --- rule 2: every parsed item fits the intake contract -------------------------------------

CONTRACT_EDGES = {
    "message_id_without_closing_bracket": FROM + b"Message-ID: <abc\r\n\r\nhi",
    "message_id_without_opening_bracket": FROM + b"Message-ID: abc>\r\n\r\nhi",
    "empty_in_reply_to_brackets": FROM + b"In-Reply-To: <>\r\n\r\nhi",
    "message_id_with_comment": FROM + b"Message-ID: <a(b)@x.example>\r\n\r\nhi",
    "message_id_with_colon": FROM + b"Message-ID: <a:b@x.example>\r\n\r\nhi",
    "message_id_over_998_bytes": FROM + b"Message-ID: <" + b"a" * 1000 + b"@x>\r\n\r\nhi",
    "reference_over_998_bytes": FROM + b"References: <" + b"r" * 1000 + b"@x>\r\n\r\nhi",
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
    "attachment_filename_over_255": one_attachment(b'filename="' + b"f" * 300 + b'.pdf"'),
    "attachment_content_type_over_255": one_attachment(
        b"filename=a.bin", b"application/" + b"x" * 300
    ),
}


@pytest.mark.parametrize(
    "raw", [*CONTRACT_EDGES.values(), *HOSTILE.values()], ids=[*CONTRACT_EDGES, *HOSTILE]
)
def test_rule2_parsed_item_fits_the_intake_contract(tmp_path: Path, raw: bytes) -> None:
    try:
        item = parse(tmp_path, raw)
    except MalformedEmailError:
        return
    fits_contract(item)


# --- rule 3: Message-ID, In-Reply-To and References -----------------------------------------

BAD_MESSAGE_IDS = {
    "no_closing_bracket": "<abc@x.example",
    "no_opening_bracket": "abc@x.example>",
    "space_without_brackets": "a b@x.example",
    "empty_brackets": "<>",
    "space_inside": "<a b@x.example>",
    "over_998_bytes": "<" + "a" * 997 + ">",
}


@pytest.mark.parametrize("value", BAD_MESSAGE_IDS.values(), ids=BAD_MESSAGE_IDS.keys())
def test_rule3_bad_message_id_gives_no_message_id_and_a_file_hash_key(
    tmp_path: Path, value: str
) -> None:
    path = write(tmp_path, "m.eml", FROM + b"Message-ID: " + value.encode() + b"\r\n\r\nhi")

    item = parse_eml(path, source="folder")

    assert item.message_id is None
    assert item.external_id == "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()
    fits_contract(item)


def test_rule3_bare_message_id_is_wrapped_in_angle_brackets(tmp_path: Path) -> None:
    item = parse(tmp_path, FROM + b"Message-ID: abc@x.example\r\n\r\nhi")

    assert (item.message_id, item.external_id) == ("<abc@x.example>", "<abc@x.example>")
    fits_contract(item)


def test_rule3_two_deliveries_of_one_bare_message_id_share_a_key(tmp_path: Path) -> None:
    original = FROM + b"To: t@x.example\r\nMessage-ID: abc@x.example\r\n\r\nhi"
    bcc_copy = (
        b"Received: from mx.x.example by mx.y.example; Tue, 1 Dec 2026 15:00:00 +0000\r\n"
        b"Delivered-To: bcc@y.example\r\n" + original
    )

    one = parse_eml(write(tmp_path, "a.eml", original), source="folder")
    other = parse_eml(write(tmp_path, "b.eml", bcc_copy), source="folder")

    assert one.external_id == other.external_id == "<abc@x.example>"


def test_rule3_bare_message_id_over_998_bytes_once_wrapped_is_bad(tmp_path: Path) -> None:
    path = write(tmp_path, "m.eml", FROM + b"Message-ID: " + b"a" * 997 + b"\r\n\r\nhi")

    item = parse_eml(path, source="folder")

    assert item.message_id is None
    assert item.external_id == "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def test_rule3_message_id_of_998_bytes_is_kept(tmp_path: Path) -> None:
    value = "<" + "a" * 996 + ">"

    item = parse(tmp_path, FROM + b"Message-ID: " + value.encode() + b"\r\n\r\nhi")

    assert (item.message_id, item.external_id) == (value, value)


def test_rule3_ids_that_differ_by_a_space_never_share_a_key(tmp_path: Path) -> None:
    spaced = parse_eml(
        write(tmp_path, "a.eml", FROM + b"Message-ID: <a b@x.example>\r\n\r\nhi"), source="folder"
    )
    joined = parse_eml(
        write(tmp_path, "b.eml", FROM + b"Message-ID: <ab@x.example>\r\n\r\nhi"), source="folder"
    )

    assert joined.message_id == "<ab@x.example>"
    assert spaced.message_id is None
    assert spaced.external_id != joined.external_id
    assert spaced.thread_key != joined.thread_key


def test_rule3_different_bad_ids_never_share_a_key(tmp_path: Path) -> None:
    one = parse_eml(
        write(tmp_path, "a.eml", FROM + b"Message-ID: <a b@x.example>\r\n\r\nhi"), source="folder"
    )
    other = parse_eml(
        write(tmp_path, "b.eml", FROM + b"Message-ID: <a  b@x.example>\r\n\r\nhi"), source="folder"
    )

    assert one.external_id != other.external_id


def test_rule3_bad_references_are_dropped_and_good_ones_keep_their_order(tmp_path: Path) -> None:
    references = b"<z@x.example> <a b@x.example> <> <m@x.example> <" + b"r" * 997 + b">"
    references += b" <a@x.example>"

    item = parse(tmp_path, FROM + b"References: " + references + b"\r\n\r\nhi")

    assert item.references == ("<z@x.example>", "<m@x.example>", "<a@x.example>")
    assert item.thread_key == "<z@x.example>"


def test_rule3_spaces_in_a_reference_are_never_glued_into_an_id(tmp_path: Path) -> None:
    item = parse(tmp_path, FROM + b"References: <a b@x.example>\r\n\r\nhi")

    assert item.references == ()
    assert "<ab@x.example>" not in texts(item)


@pytest.mark.parametrize("value", ["<a b@x.example>", "<>", "p@x.example>", "<p@x.example"])
def test_rule3_bad_in_reply_to_is_dropped(tmp_path: Path, value: str) -> None:
    path = write(tmp_path, "m.eml", FROM + b"In-Reply-To: " + value.encode() + b"\r\n\r\nhi")

    item = parse_eml(path, source="folder")

    assert item.in_reply_to is None
    assert item.thread_key == item.external_id


def test_rule3_in_reply_to_keeps_its_good_id_after_a_bad_one(tmp_path: Path) -> None:
    item = parse(tmp_path, FROM + b"In-Reply-To: <> <p@x.example>\r\n\r\nhi")

    assert item.in_reply_to == "<p@x.example>"


# --- rule 4: Date ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "date",
    [
        "not a date",
        "Fri, 31 Dec 9999 23:00:00 -0500",
        "Fri, 31 Dec 9999 23:59:59 -1400",
        "Mon, 1 Dec 99999 12:00:00 +0000",
        "Mon, 32 Dec 2026 25:61:00 +0000",
    ],
)
def test_rule4_date_the_stdlib_cannot_read_or_past_the_calendar_gives_the_file_time(
    tmp_path: Path, date: str
) -> None:
    item = parse(tmp_path, FROM + b"Date: " + date.encode() + b"\r\n\r\nhi")

    assert item.received_at == FILE_TIME
    assert item.received_at.utcoffset() == timedelta(0)


@pytest.mark.parametrize(
    ("date", "expected"),
    [
        ("Fri, 31 Dec 9999 23:00:00 +0100", datetime(9999, 12, 31, 22, tzinfo=UTC)),
        ("Fri, 31 Dec 9999 23:59:59 +0000", datetime(9999, 12, 31, 23, 59, 59, tzinfo=UTC)),
        ("Tue, 1 Dec 2026 10:00:00 -0500", datetime(2026, 12, 1, 15, tzinfo=UTC)),
    ],
)
def test_rule4_date_inside_the_calendar_in_utc_is_kept(
    tmp_path: Path, date: str, expected: datetime
) -> None:
    item = parse(tmp_path, FROM + b"Date: " + date.encode() + b"\r\n\r\nhi")

    assert item.received_at == expected
    assert item.received_at.utcoffset() == timedelta(0)


# --- rule 5: limits and NUL -----------------------------------------------------------------


def test_rule5_subject_is_cut_to_10000_characters(tmp_path: Path) -> None:
    long = parse(tmp_path, FROM + b"Subject: " + b"s" * 10_001 + b"\r\n\r\nhi")
    exact = parse(tmp_path, FROM + b"Subject: " + b"t" * 10_000 + b"\r\n\r\nhi")

    assert long.subject == "s" * 10_000
    assert exact.subject == "t" * 10_000


def test_rule5_sender_over_320_characters_is_empty(tmp_path: Path) -> None:
    long = parse(tmp_path, b"From: " + b"a" * 311 + b"@b.example\r\n\r\nhi")
    exact = parse(tmp_path, b"From: " + b"a" * 310 + b"@b.example\r\n\r\nhi")

    assert long.sender == ""
    assert exact.sender == "a" * 310 + "@b.example"


def test_rule5_header_with_a_name_over_255_is_left_out(tmp_path: Path) -> None:
    long_name, exact_name = "X-" + "n" * 254, "X-" + "m" * 253
    raw = FROM + f"{long_name}: v\r\n{exact_name}: w\r\nX-After: z\r\n\r\nhi".encode()

    item = parse(tmp_path, raw)

    assert item.headers == (("From", "a@b.example"), (exact_name, "w"), ("X-After", "z"))


def test_rule5_header_value_is_cut_to_100000_characters(tmp_path: Path) -> None:
    raw = FROM + b"X-Long: " + b"v" * 100_001 + b"\r\nX-Exact: " + b"w" * 100_000 + b"\r\n\r\nhi"

    item = parse(tmp_path, raw)

    assert dict(item.headers)["X-Long"] == "v" * 100_000
    assert dict(item.headers)["X-Exact"] == "w" * 100_000


def test_rule5_only_the_first_1000_headers_are_kept(tmp_path: Path) -> None:
    raw = FROM + b"".join(b"X-H%d: v\r\n" % n for n in range(1000)) + b"\r\nhi"

    item = parse(tmp_path, raw)

    assert len(item.headers) == 1000
    assert item.headers[0] == ("From", "a@b.example")
    assert item.headers[-1] == ("X-H998", "v")


def test_rule5_only_the_first_500_references_are_kept(tmp_path: Path) -> None:
    ids = [f"<r{n}@x.example>" for n in range(501)]

    item = parse(tmp_path, FROM + b"References: " + " ".join(ids).encode() + b"\r\n\r\nhi")

    assert item.references == tuple(ids[:500])


def test_rule5_only_the_first_200_attachments_are_kept(tmp_path: Path) -> None:
    item = parse(tmp_path, FROM + attachments(201))

    assert [a.filename for a in item.attachments] == [f"f{n}.pdf" for n in range(200)]


def test_rule5_long_filename_is_cut_to_255_keeping_its_extension(tmp_path: Path) -> None:
    item = parse(tmp_path, one_attachment(b'filename="' + b"f" * 300 + b'.pdf"'))

    (attachment,) = item.attachments
    assert len(attachment.filename) == 255
    assert attachment.filename == "f" * 251 + ".pdf"


@pytest.mark.parametrize("name", ["f" * 300, "f" * 300 + "." + "x" * 17])
def test_rule5_long_filename_without_a_short_extension_is_cut_to_255(
    tmp_path: Path, name: str
) -> None:
    item = parse(tmp_path, one_attachment(b'filename="' + name.encode() + b'"'))

    (attachment,) = item.attachments
    assert 0 < len(attachment.filename) <= 255


def test_rule5_filename_of_255_is_kept(tmp_path: Path) -> None:
    name = "f" * 251 + ".pdf"

    item = parse(tmp_path, one_attachment(b'filename="' + name.encode() + b'"'))

    assert item.attachments[0].filename == name


def test_rule5_content_type_is_at_most_255_characters(tmp_path: Path) -> None:
    item = parse(tmp_path, one_attachment(b"filename=a.bin", b"application/" + b"x" * 300))

    (attachment,) = item.attachments
    assert 0 < len(attachment.content_type) <= 255


def test_rule5_nul_is_removed_from_every_text_field(tmp_path: Path) -> None:
    raw = (
        b"From: " + encoded(b"Mi\x00ke") + b" <a@b.example>\r\n"
        b"Subject: " + encoded(b"a\x00b") + b"\r\n"
        b"X-Note: " + encoded(b"n\x00ote") + b"\r\n"
        b"Content-Type: multipart/mixed; boundary=zz\r\n\r\n"
        b"--zz\r\nContent-Type: text/plain\r\n\r\nhi\x00there\r\n"
        b"--zz\r\nContent-Type: application/pdf\r\n"
        b"Content-Disposition: attachment; filename*=utf-8''a%00b.pdf\r\n\r\nx\r\n"
        b"--zz--\r\n"
    )

    item = parse(tmp_path, raw)

    assert all("\x00" not in text for text in texts(item))
    assert item.subject == "ab"
    assert item.body.startswith("hithere")
    assert ("X-Note", "note") in item.headers
    assert [a.filename for a in item.attachments] == ["ab.pdf"]
    fits_contract(item)


# --- rule 6: FolderSource yields a SourceReject for a file without headers ------------------


def test_rule6_folder_rejects_the_file_without_headers_and_reads_the_rest(tmp_path: Path) -> None:
    write(tmp_path, "03_c.eml", FROM + b"Message-ID: <c@x.example>\r\n\r\nhi")
    write(tmp_path, "02_bad.eml", b"just some bytes, no header lines\n")
    write(tmp_path, "01_a.eml", FROM + b"Message-ID: <a@x.example>\r\n\r\nhi")
    write(tmp_path, "04_empty.eml", b"")

    fetched = list(FolderSource(tmp_path).fetch_new())

    reject_type = _new("mca_intake.adapters.base", "SourceReject")
    assert [type(entry).__name__ for entry in fetched] == [
        "InboundItem",
        "SourceReject",
        "InboundItem",
        "SourceReject",
    ]
    first, bad, last, empty = fetched
    assert (first.external_id, last.external_id) == ("<a@x.example>", "<c@x.example>")
    assert bad == reject_type(source="folder", external_id="02_bad.eml", reason="malformed_email")
    assert empty == reject_type(
        source="folder", external_id="04_empty.eml", reason="malformed_email"
    )


def test_rule6_source_reject_is_a_frozen_dataclass_without_content() -> None:
    reject = source_reject("02_bad.eml")

    assert dataclasses.is_dataclass(reject)
    assert {f.name for f in dataclasses.fields(reject)} == {"source", "external_id", "reason"}
    with pytest.raises(dataclasses.FrozenInstanceError):
        reject.reason = "other"


# --- filter fixtures ------------------------------------------------------------------------


def fixture_email(name: str) -> InboundItem:
    return parse_eml(FIXTURES / name, source="folder")


def plain(
    *headers: tuple[str, str],
    message_id: str | None = None,
    references: tuple[str, ...] = (),
    subject: str = "Hello",
    body: str = "Hi there",
) -> InboundItem:
    own_id = message_id or f"<{uuid.uuid4()}@x.example>"
    return InboundItem(
        source="folder",
        external_id=own_id,
        sender="someone@x.example",
        received_at=T0,
        body=body,
        thread_key=references[0] if references else own_id,
        message_id=own_id,
        references=references,
        subject=subject,
        headers=headers,
    )


class MixedSource:
    """A source that yields the given items and rejects in order."""

    name = "folder"

    def __init__(self, *entries: object) -> None:
        self.entries = entries

    def fetch_new(self) -> Iterator[Any]:
        yield from self.entries


@pytest.fixture
def filter_client(client_as: Callable[[Role], TestClient]) -> TestClient:
    return client_as(Role.FILTER)


@pytest.fixture
def requests(filter_client: TestClient) -> list[httpx.Request]:
    sent: list[httpx.Request] = []
    filter_client.event_hooks = {"request": [sent.append], "response": []}
    return sent


@pytest.fixture
def api(filter_client: TestClient, requests: list[httpx.Request]) -> IntakeApiClient:
    return IntakeApiClient(filter_client)


def rows(session: Session, message_id: str | None = None) -> int:
    query = select(func.count()).select_from(InboundItemRecord)
    if message_id is not None:
        query = query.where(InboundItemRecord.message_id == message_id)
    return session.scalar(query) or 0


def counts(session: Session) -> dict[str, int]:
    tables = {"items": InboundItemRecord, "cases": Case, "flags": CaseFlag, "events": Event}
    return {
        name: session.scalar(select(func.count()).select_from(table)) or 0
        for name, table in tables.items()
    }


def decisions(session: Session) -> dict[str, tuple[str | None, str | None, uuid.UUID | None]]:
    found = session.execute(
        select(
            InboundItemRecord.external_id,
            InboundItemRecord.decision,
            InboundItemRecord.classification,
            InboundItemRecord.case_id,
        )
    )
    return {external_id: (kind, label, case_id) for external_id, kind, label, case_id in found}


def summary(results: list[FilterResult]) -> list[tuple[str, str, str]]:
    return [(r.external_id, r.outcome, r.reason) for r in results]


def nul_subject(message_id: str = "<nul@x.example>") -> InboundItem:
    """An email the API refuses with 422: PostgreSQL cannot store U+0000."""
    return plain(message_id=message_id, subject="bad\x00subject")


def mock_api(handler: Callable[[httpx.Request], httpx.Response]) -> IntakeApiClient:
    http = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://api.test")
    return IntakeApiClient(http, api_key=SecretStr(API_KEYS[Role.FILTER]))


def in_front_of(
    target: TestClient, answer: Callable[[httpx.Request], httpx.Response | None]
) -> IntakeApiClient:
    """A client whose requests go to `answer` first; when it gives `None`, to the real API."""

    def handler(request: httpx.Request) -> httpx.Response:
        own = answer(request)
        if own is not None:
            return own
        real = target.request(
            request.method,
            request.url.path,
            content=request.content or None,
            headers={
                "Authorization": request.headers["Authorization"],
                "Content-Type": "application/json",
            },
        )
        return httpx.Response(real.status_code, content=real.content, headers=real.headers)

    return mock_api(handler)


# --- rule 7: a rejected email is quarantined and the run goes on ----------------------------


def test_rule7_folder_reject_gives_rejected_and_the_emails_after_it_are_filtered(
    tmp_path: Path, api: IntakeApiClient, session: Session, requests: list[httpx.Request]
) -> None:
    write(tmp_path, "01.eml", (FIXTURES / "case_01/01_submission.eml").read_bytes())
    write(tmp_path, "02.eml", b"just some bytes, no header lines\n")
    write(tmp_path, "03.eml", (FIXTURES / "case_08/01_auto_reply.eml").read_bytes())

    results = run_filter(FolderSource(tmp_path), api)

    assert [(r.outcome, r.reason) for r in results] == [
        ("agent", ""),
        ("rejected", "malformed_email"),
        ("noise", "Auto-Submitted: auto-replied; Precedence: bulk; X-Autoreply: yes"),
    ]
    rejected = results[1]
    assert (rejected.external_id, rejected.inbound_item_id) == ("02.eml", None)
    assert all(r.inbound_item_id is not None for r in (results[0], results[2]))
    assert rows(session) == 2
    assert [r.url.path for r in requests if r.method == "POST"].count("/inbound") == 2


def test_rule7_source_reject_makes_no_api_call(
    api: IntakeApiClient, requests: list[httpx.Request]
) -> None:
    results = run_filter(MixedSource(source_reject("bad.eml")), api)

    assert summary(results) == [("bad.eml", "rejected", "malformed_email")]
    assert results[0].inbound_item_id is None
    assert requests == []


def test_rule7_409_on_store_rejects_the_email_and_writes_nothing_for_it(
    api: IntakeApiClient, session: Session
) -> None:
    first = fixture_email("case_01/01_submission.eml")
    clash = replace(
        fixture_email("case_02/01_reply_with_statement.eml"), external_id=first.external_id
    )
    after = plain(message_id="<after-409@x.example>")

    results = run_filter(ListSource(first, clash, after), api)

    assert [r.outcome for r in results] == ["agent", "rejected", "agent"]
    assert results[1].reason == "api_rejected_409"
    assert results[1].external_id == first.external_id
    assert results[1].inbound_item_id is None
    assert rows(session, str(clash.message_id)) == 0
    assert rows(session, "<after-409@x.example>") == 1


def test_rule7_422_on_store_rejects_the_email_and_writes_nothing_for_it(
    api: IntakeApiClient, session: Session
) -> None:
    before_item = plain(message_id="<before-422@x.example>")
    after_item = plain(("X-Autoreply", "yes"), message_id="<after-422@x.example>")

    before_counts = counts(session)
    results = run_filter(ListSource(before_item, nul_subject(), after_item), api)

    assert summary(results) == [
        ("<before-422@x.example>", "agent", ""),
        ("<nul@x.example>", "rejected", "api_rejected_422"),
        ("<after-422@x.example>", "noise", "X-Autoreply: yes"),
    ]
    assert results[1].inbound_item_id is None
    assert rows(session, "<nul@x.example>") == 0
    assert counts(session)["items"] == before_counts["items"] + 2


def test_rule7_received_at_past_the_calendar_is_rejected_by_the_api_and_the_run_goes_on(
    api: IntakeApiClient, session: Session
) -> None:
    far = replace(
        plain(message_id="<far@x.example>"),
        received_at=datetime(9999, 12, 31, 23, tzinfo=timezone(timedelta(hours=-5))),
    )
    after = plain(message_id="<after-far@x.example>")

    results = run_filter(ListSource(far, after), api)

    assert summary(results) == [
        ("<far@x.example>", "rejected", "api_rejected_422"),
        ("<after-far@x.example>", "agent", ""),
    ]
    assert rows(session, "<far@x.example>") == 0


@pytest.mark.parametrize(
    ("call", "status"), [("candidates", 409), ("stored_email", 422), ("decision", 409)]
)
def test_rule7_api_rejection_on_any_later_call_rejects_only_that_email(
    status: int, call: str
) -> None:
    ids = {"<one@x.example>": uuid.uuid4(), "<two@x.example>": uuid.uuid4()}
    first_id = ids["<one@x.example>"]
    stored: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "POST" and path == "/inbound":
            external_id = json.loads(request.content)["external_id"]
            stored.append(external_id)
            duplicate = call == "stored_email" and external_id == "<one@x.example>"
            return httpx.Response(201, json={"id": str(ids[external_id]), "duplicate": duplicate})
        if path.startswith(f"/inbound/{first_id}") and path.endswith(call_path(call)):
            return httpx.Response(status, json={"detail": "refused"})
        if path.endswith("/candidates"):
            return httpx.Response(200, json=[])
        if path.endswith("/decision"):
            return httpx.Response(201, json={})
        return httpx.Response(
            200,
            json={"classification": None, "headers": [], "attachments": [], "raw_sha256": None},
        )

    first = plain(("X-Autoreply", "yes"), message_id="<one@x.example>")
    second = plain(message_id="<two@x.example>")

    results = run_filter(ListSource(first, second), mock_api(handler))

    assert stored == ["<one@x.example>", "<two@x.example>"]
    assert summary(results) == [
        ("<one@x.example>", "rejected", f"api_rejected_{status}"),
        ("<two@x.example>", "agent", ""),
    ]
    assert results[0].inbound_item_id is None
    assert results[1].inbound_item_id == ids["<two@x.example>"]


def call_path(call: str) -> str:
    return {"candidates": "/candidates", "decision": "/decision", "stored_email": ""}[call]


def test_rule7_rerun_rejects_the_same_email_again_and_creates_nothing_twice(
    api: IntakeApiClient, session: Session
) -> None:
    good = plain(message_id="<good@x.example>")
    run_filter(ListSource(good, nul_subject()), api)
    after_first = (counts(session), decisions(session))

    again = run_filter(ListSource(good, nul_subject()), api)

    assert (counts(session), decisions(session)) == after_first
    assert [r.outcome for r in again] == ["agent", "rejected"]


# --- rule 8: a transient or configuration error stops the run -------------------------------


def _network_error(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("connection refused", request=request)


def _timeout(request: httpx.Request) -> httpx.Response:
    raise httpx.ReadTimeout("timed out", request=request)


def _status(code: int) -> Callable[[httpx.Request], httpx.Response]:
    return lambda request: httpx.Response(code, json={"detail": "refused"})


TRANSIENT: dict[str, Callable[[httpx.Request], httpx.Response]] = {
    "500": _status(500),
    "502": _status(502),
    "503": _status(503),
    "504": _status(504),
    "429": _status(429),
    "network_error": _network_error,
    "timeout": _timeout,
}
CONFIGURATION = [400, 401, 403, 404, 405]


@pytest.mark.parametrize("failure", TRANSIENT.values(), ids=TRANSIENT.keys())
def test_rule8_transient_failure_stops_the_run_with_api_unavailable(
    filter_client: TestClient,
    session: Session,
    failure: Callable[[httpx.Request], httpx.Response],
) -> None:
    def answer(request: httpx.Request) -> httpx.Response | None:
        if request.method == "POST" and b"<second@x.example>" in request.content:
            return failure(request)
        return None

    items = [plain(message_id=f"<{name}@x.example>") for name in ("first", "second", "third")]

    with pytest.raises(api_unavailable()) as raised:
        run_filter(ListSource(*items), in_front_of(filter_client, answer))

    assert isinstance(raised.value, IntakeApiError)
    assert rows(session, "<first@x.example>") == 1
    assert rows(session, "<second@x.example>") == 0
    assert rows(session, "<third@x.example>") == 0


@pytest.mark.parametrize("status", CONFIGURATION)
def test_rule8_other_4xx_stops_the_run_with_intake_api_error(
    filter_client: TestClient, session: Session, status: int
) -> None:
    def answer(request: httpx.Request) -> httpx.Response | None:
        if request.url.path.endswith("/candidates") and len(seen) == 2:
            return httpx.Response(status, json={"detail": "refused"})
        if request.method == "POST":
            seen.append(request)
        return None

    seen: list[httpx.Request] = []
    items = [plain(message_id=f"<{name}@x.example>") for name in ("first", "second", "third")]

    with pytest.raises(IntakeApiError) as raised:
        run_filter(ListSource(*items), in_front_of(filter_client, answer))

    assert not isinstance(raised.value, api_rejected())
    assert not isinstance(raised.value, api_unavailable())
    assert rows(session, "<first@x.example>") == 1
    assert rows(session, "<third@x.example>") == 0


def test_rule8_rerun_after_a_stop_finishes_and_creates_nothing_twice(
    filter_client: TestClient, session: Session, client: TestClient
) -> None:
    failing = {"on": True}

    def answer(request: httpx.Request) -> httpx.Response | None:
        stop = failing["on"] and b"<late@x.example>" in request.content
        return httpx.Response(503) if stop else None

    items = [
        plain(message_id="<keep@x.example>"),
        plain(("X-Autoreply", "yes"), message_id="<away@x.example>"),
        plain(message_id="<late@x.example>"),
    ]
    api = in_front_of(filter_client, answer)

    with pytest.raises(api_unavailable()):
        run_filter(ListSource(*items), api)
    assert rows(session, "<late@x.example>") == 0
    failing["on"] = False
    results = run_filter(ListSource(*items), api)
    after = (counts(session), decisions(session))
    again = run_filter(ListSource(*items), api)

    assert [r.outcome for r in results] == ["agent", "duplicate", "agent"]
    assert [r.outcome for r in again] == ["agent", "duplicate", "agent"]
    assert (counts(session), decisions(session)) == after
    for message_id in ("<keep@x.example>", "<away@x.example>", "<late@x.example>"):
        assert rows(session, message_id) == 1


# --- rule 9: a copy never decides for the original ------------------------------------------

SIGNS = [
    (("X-Autoreply", "yes"),),
    (("Auto-Submitted", "auto-replied"), ("Precedence", "bulk")),
    (("Precedence", "bulk"),),
    (("List-Id", "<list.x.example>"),),
]


@pytest.mark.parametrize(
    ("signs", "other_mailbox"),
    [
        pytest.param(SIGNS[0], False, id="autoreply-same_key"),
        pytest.param(SIGNS[1], True, id="auto_submitted-other_key"),
        pytest.param(SIGNS[2], False, id="bulk-same_key"),
        pytest.param(SIGNS[3], True, id="list-other_key"),
    ],
)
def test_rule9_later_copy_with_noise_signs_of_an_undecided_email_goes_to_the_agent(
    api: IntakeApiClient,
    client: TestClient,
    requests: list[httpx.Request],
    signs: tuple[tuple[str, str], ...],
    other_mailbox: bool,
) -> None:
    original = plain(message_id="<orig@x.example>")
    copy = replace(original, headers=signs)
    if other_mailbox:
        copy = replace(copy, external_id="sha256:" + "c" * 64)
    (first,) = run_filter(ListSource(original), api)
    requests.clear()

    (again,) = run_filter(ListSource(copy), api)

    assert first.outcome == "agent"
    assert (again.outcome, again.inbound_item_id) == ("agent", first.inbound_item_id)
    assert not [r for r in requests if r.url.path.endswith("/decision")]
    stored = client.get(f"/inbound/{first.inbound_item_id}")
    assert stored.json()["classification"] is None
    assert str(first.inbound_item_id) in [e["id"] for e in client.get("/inbound/new").json()]


def test_rule9_auto_reply_copy_in_a_case_thread_goes_to_the_agent_with_the_case(
    api: IntakeApiClient, client: TestClient, session: Session
) -> None:
    case_id = seed_case(session, thread_key=CASE_THREAD)
    original = plain(message_id="<in-case@x.example>", references=(CASE_THREAD,))
    (first,) = run_filter(ListSource(original), api)

    (again,) = run_filter(ListSource(replace(original, headers=SIGNS[0])), api)

    assert first.candidate_case_ids == (case_id,)
    assert (again.outcome, again.candidate_case_ids) == ("agent", (case_id,))
    assert client.get(f"/inbound/{first.inbound_item_id}").json()["classification"] is None


def test_rule9_copy_of_a_decided_email_is_a_duplicate_and_changes_nothing(
    api: IntakeApiClient, session: Session
) -> None:
    original = plain(("X-Autoreply", "yes"), message_id="<decided@x.example>")
    (first,) = run_filter(ListSource(original), api)
    after = decisions(session)

    (again,) = run_filter(ListSource(replace(original, headers=())), api)

    assert first.outcome == "noise"
    assert (again.outcome, again.inbound_item_id) == ("duplicate", first.inbound_item_id)
    assert decisions(session) == after


def test_rule9_copy_in_the_same_run_goes_to_the_agent(
    api: IntakeApiClient, session: Session
) -> None:
    original = plain(message_id="<same-run@x.example>")

    results = run_filter(ListSource(original, replace(original, headers=SIGNS[1])), api)

    assert [r.outcome for r in results] == ["agent", "agent"]
    assert decisions(session)["<same-run@x.example>"][1] is None


# --- rule 10: IntakeApiClient error classes -------------------------------------------------


def test_rule10_error_classes_of_the_contract() -> None:
    assert issubclass(transient_error(), IntakeError)
    assert issubclass(permanent_error(), IntakeError)
    assert issubclass(api_rejected(), IntakeApiError)
    assert issubclass(api_rejected(), permanent_error())
    assert issubclass(api_unavailable(), IntakeApiError)
    assert issubclass(api_unavailable(), transient_error())
    assert not issubclass(api_rejected(), transient_error())
    assert not issubclass(api_unavailable(), permanent_error())


ITEM_ID = uuid.uuid4()
SECRET_SUBJECT = "Confidential deal for Marbleton Deli"
SECRET_DETAIL = "detail-text-that-must-not-be-echoed"

CALLS: dict[str, tuple[str, str, Callable[[IntakeApiClient], object]]] = {
    "store": (
        "POST",
        "/inbound",
        lambda c: c.store(plain(message_id="<c@x.example>", subject=SECRET_SUBJECT)),
    ),
    "stored_email": ("GET", f"/inbound/{ITEM_ID}", lambda c: c.stored_email(ITEM_ID)),
    "candidates": ("GET", f"/inbound/{ITEM_ID}/candidates", lambda c: c.candidates(ITEM_ID)),
    "record_noise": (
        "POST",
        f"/inbound/{ITEM_ID}/decision",
        lambda c: c.record_noise(ITEM_ID, None, "X-Autoreply: yes"),
    ),
}


def _raised(call: str, handler: Callable[[httpx.Request], httpx.Response]) -> Exception:
    _, _, invoke = CALLS[call]
    with pytest.raises(IntakeApiError) as raised:
        invoke(mock_api(handler))
    return raised.value


@pytest.mark.parametrize(
    ("call", "status"),
    [("store", 409), ("stored_email", 422), ("candidates", 409), ("record_noise", 422)],
)
def test_rule10_409_and_422_raise_api_rejected_with_the_status(call: str, status: int) -> None:
    error = _raised(call, _status(status))

    assert isinstance(error, api_rejected())
    assert isinstance(error, permanent_error())
    assert not isinstance(error, api_unavailable())
    assert getattr(error, "status", None) == status


@pytest.mark.parametrize(
    ("call", "failure"),
    [
        pytest.param(call, TRANSIENT[name], id=f"{name}-{call}")
        for call, name in [
            ("store", "500"),
            ("store", "network_error"),
            ("stored_email", "503"),
            ("stored_email", "timeout"),
            ("candidates", "504"),
            ("candidates", "network_error"),
            ("record_noise", "429"),
            ("record_noise", "timeout"),
            ("store", "502"),
        ]
    ],
)
def test_rule10_429_5xx_network_and_timeout_raise_api_unavailable(
    call: str, failure: Callable[[httpx.Request], httpx.Response]
) -> None:
    error = _raised(call, failure)

    assert isinstance(error, api_unavailable())
    assert isinstance(error, transient_error())
    assert not isinstance(error, api_rejected())


@pytest.mark.parametrize(
    ("call", "status"),
    [
        ("store", 400),
        ("stored_email", 401),
        ("candidates", 403),
        ("record_noise", 404),
        ("store", 405),
        ("stored_email", 418),
        ("candidates", 300),
    ],
)
def test_rule10_other_non_2xx_raise_a_plain_intake_api_error(call: str, status: int) -> None:
    error = _raised(call, _status(status))

    assert not isinstance(error, api_rejected())
    assert not isinstance(error, api_unavailable())


@pytest.mark.parametrize("call", CALLS)
@pytest.mark.parametrize("status", [409, 422, 503, 400])
def test_rule10_error_text_names_method_path_and_code_without_body_or_content(
    call: str, status: int
) -> None:
    method, path, _ = CALLS[call]

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json={"detail": SECRET_DETAIL})

    message = str(_raised(call, handler))

    for part in (method, path, str(status)):
        assert part in message
    assert SECRET_DETAIL not in message
    assert SECRET_SUBJECT not in message


# --- rule 11: received_at outside the calendar in UTC ---------------------------------------


@pytest.mark.parametrize(
    "when",
    [
        "9999-12-31T23:00:00-05:00",
        "9999-12-31T23:59:59-00:01",
        "0001-01-01T00:30:00+01:00",
        "0001-01-01T00:00:00+14:00",
    ],
)
def test_rule11_received_at_outside_the_calendar_in_utc_is_422_and_writes_nothing(
    filter_client: TestClient, session: Session, when: str
) -> None:
    before = counts(session)

    response = filter_client.post("/inbound", json=inbound_body(received_at=when))

    assert response.status_code == 422, response.text
    assert counts(session) == before


@pytest.mark.parametrize(
    "when",
    ["0001-01-01T00:00:00Z", "9999-12-31T23:59:59Z", "9999-12-31T22:00:00-01:59"],
)
def test_rule11_received_at_at_the_calendar_edges_is_stored_and_reads_back(
    filter_client: TestClient, client: TestClient, when: str
) -> None:
    created = filter_client.post("/inbound", json=inbound_body(received_at=when))
    assert created.status_code == 201, created.text
    item_id = created.json()["id"]

    one = client.get(f"/inbound/{item_id}")
    new = client.get("/inbound/new", params={"limit": 500})

    assert (one.status_code, new.status_code) == (200, 200)
    assert datetime.fromisoformat(one.json()["received_at"]) == datetime.fromisoformat(when)
    assert item_id in [entry["id"] for entry in new.json()]


# --- rule 12: NUL in a decision or a flag ---------------------------------------------------

NUL_BODIES: dict[str, tuple[str, Role, dict[str, Any]]] = {
    "decision_noise_reason": ("decision", Role.FILTER, {"kind": "noise", "reason": "a\x00"}),
    "decision_new_case_company": (
        "decision",
        Role.HUMAN,
        {"kind": "new_case", "company": "Marbleton\x00 Deli"},
    ),
    "decision_new_case_reason": (
        "decision",
        Role.HUMAN,
        {"kind": "new_case", "company": "Marbleton Deli", "reason": "new\x00"},
    ),
    "decision_flag_kind": (
        "decision",
        Role.HUMAN,
        {"kind": "flag", "flag_kind": "k\x00", "classification": "reply"},
    ),
    "decision_flag_reason": (
        "decision",
        Role.HUMAN,
        {"kind": "flag", "flag_kind": "k", "classification": "reply", "reason": "\x00"},
    ),
    "flag_kind": ("flags", Role.HUMAN, {"kind": "k\x00", "severity": "soft", "reason": "r"}),
    "flag_reason": ("flags", Role.HUMAN, {"kind": "k", "severity": "soft", "reason": "r\x00"}),
}


def _post(
    client: TestClient, item_id: uuid.UUID, route: str, role: Role, body: dict[str, Any]
) -> httpx.Response:
    if route == "flags":
        return client.post(
            "/flags", json={"inbound_item_id": str(item_id), **body}, headers=bearer(role)
        )
    return client.post(f"/inbound/{item_id}/decision", json=body, headers=bearer(role))


def _without_nul(body: dict[str, Any]) -> dict[str, Any]:
    return {key: v.replace("\x00", "") if isinstance(v, str) else v for key, v in body.items()}


@pytest.mark.parametrize(("route", "role", "body"), NUL_BODIES.values(), ids=NUL_BODIES.keys())
def test_rule12_nul_in_a_decision_or_flag_is_422_and_writes_nothing(
    client: TestClient, session: Session, route: str, role: Role, body: dict[str, Any]
) -> None:
    item_id = seed_email(session)
    before = (counts(session), decisions(session))

    response = _post(client, item_id, route, role, body)

    assert response.status_code == 422, response.text
    assert (counts(session), decisions(session)) == before


@pytest.mark.parametrize(("route", "role", "body"), NUL_BODIES.values(), ids=NUL_BODIES.keys())
def test_rule12_the_same_body_without_nul_is_accepted(
    client: TestClient, session: Session, route: str, role: Role, body: dict[str, Any]
) -> None:
    item_id = seed_email(session)

    response = _post(client, item_id, route, role, _without_nul(body))

    assert response.status_code in (200, 201), response.text


# --- rule 13: one log record per email, without content -------------------------------------


def _record_text(record: logging.LogRecord) -> str:
    return record.getMessage() + " " + repr(record.__dict__)


def test_rule13_one_record_per_email_with_outcome_and_no_content(
    api: IntakeApiClient,
    session: Session,
    caplog: pytest.LogCaptureFixture,
) -> None:
    submission = fixture_email("case_01/01_submission.eml")
    auto_reply = fixture_email("case_08/01_auto_reply.eml")
    clash = replace(
        fixture_email("case_02/01_reply_with_statement.eml"), external_id="<clash@x.example>"
    )
    seed_email(session, external_id="<clash@x.example>", message_id="<other@x.example>")
    refused = replace(
        nul_subject("<refused@x.example>"),
        subject="Secret Subject Of A Refused Email\x00",
        body="Refused body text that is private",
        sender="private.sender@hidden.example",
        headers=(("X-Private", "private-header-value"),),
    )
    entries = [
        source_reject("01-bad-file.eml"),
        submission,
        auto_reply,
        clash,
        refused,
        submission,
    ]
    caplog.set_level(logging.DEBUG)

    results = run_filter(MixedSource(*entries), api)

    assert [r.outcome for r in results] == [
        "rejected",
        "agent",
        "noise",
        "rejected",
        "rejected",
        "agent",
    ]
    own = [r for r in caplog.records if r.name.startswith("mca_intake")]
    for external_id in ("01-bad-file.eml", auto_reply.external_id, "<refused@x.example>"):
        mentioning = [r for r in own if external_id in _record_text(r)]
        assert len(mentioning) == 1, external_id
    assert len([r for r in own if submission.external_id in _record_text(r)]) == 2
    for result in results:
        assert any(
            result.external_id in _record_text(r) and result.outcome in _record_text(r) for r in own
        )
    refused_record = next(r for r in own if "<refused@x.example>" in _record_text(r))
    assert "api_rejected_422" in _record_text(refused_record)
    clash_record = next(r for r in own if "<clash@x.example>" in _record_text(r))
    assert "api_rejected_409" in _record_text(clash_record)

    logged = "\n".join(_record_text(r) for r in caplog.records)
    for item in (submission, auto_reply, clash, refused):
        for secret in private_values(item):
            assert secret not in logged, secret
    assert "Secret Subject" not in logged


def private_values(item: InboundItem) -> list[str]:
    """The subject, sender, body lines and header values of an email, ids aside."""
    ids = {"message-id", "in-reply-to", "references"}
    values = [item.subject, item.sender]
    values += [line.strip() for line in item.body.splitlines()]
    values += [value for name, value in item.headers if name.lower() not in ids]
    return [value for value in values if len(value) >= 8]


# --- rule 7: the shape of a rejected result ------------------------------------------
