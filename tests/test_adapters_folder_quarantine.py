"""Unit tests of the folder adapter's robustness: every parsed email fits the intake contract."""

import email.policy
import hashlib
import os
from collections.abc import Callable
from datetime import UTC, datetime
from email.message import EmailMessage, Message
from email.parser import BytesParser
from email.policy import Policy
from pathlib import Path
from typing import NoReturn

import pytest

from mca_intake.adapters import FolderSource, InboundItem, SourceReject
from mca_intake.adapters.folder import MALFORMED_EMAIL, _as_text, parse_eml
from mca_intake.adapters.intake_api import inbound_payload
from mca_intake.api.inbound import InboundIn

FROM = b"From: a@b.example\r\n"
FILE_TIME = datetime(2026, 12, 3, 9, 30, tzinfo=UTC)


def parse(tmp_path: Path, raw: bytes) -> InboundItem:
    path = tmp_path / "m.eml"
    path.write_bytes(raw)
    os.utime(path, (FILE_TIME.timestamp(), FILE_TIME.timestamp()))
    item = parse_eml(path, source="folder")
    InboundIn.model_validate(inbound_payload(item))
    return item


def sha256_id(raw: bytes) -> str:
    return "sha256:" + hashlib.sha256(raw).hexdigest()


@pytest.mark.parametrize(
    "value",
    [b"<abc", b"abc>", b"a b@x", b"<>", b"<a b@x>", b"<a@x> <b@x>", b"<" + b"a" * 1000 + b"@x>"],
)
def test_invalid_message_id_is_none_and_the_key_is_the_file_hash(
    tmp_path: Path, value: bytes
) -> None:
    raw = FROM + b"Message-ID: " + value + b"\r\n\r\nhi"

    item = parse(tmp_path, raw)

    assert item.message_id is None
    assert item.external_id == sha256_id(raw)
    assert item.thread_key == item.external_id


def test_ids_with_and_without_whitespace_are_not_joined(tmp_path: Path) -> None:
    spaced = parse(tmp_path, FROM + b"Message-ID: <a b@x>\r\n\r\nhi")
    joined = parse(tmp_path, FROM + b"Message-ID: <ab@x>\r\n\r\nhi")

    assert joined.external_id == "<ab@x>"
    assert spaced.external_id != joined.external_id


def test_message_id_with_comment_or_colon_is_kept(tmp_path: Path) -> None:
    item = parse(tmp_path, FROM + b"Message-ID: <a(b):c@x.example>\r\n\r\nhi")

    assert item.message_id == "<a(b):c@x.example>"


def test_message_id_of_998_bytes_is_kept(tmp_path: Path) -> None:
    own_id = b"<" + b"a" * 994 + b"@x>"

    assert parse(tmp_path, FROM + b"Message-ID: " + own_id + b"\r\n\r\nhi").message_id == (
        own_id.decode()
    )


def test_invalid_reply_ids_are_dropped_and_valid_ones_keep_their_order(tmp_path: Path) -> None:
    raw = (
        FROM
        + b"In-Reply-To: <> <x y@z> <r2@x>\r\n"
        + b"References: <r1@x> <bad id> <> <r2@x> <r1@x> plain@x\r\n\r\nhi"
    )

    item = parse(tmp_path, raw)

    assert item.in_reply_to == "<r2@x>"
    assert item.references == ("<r1@x>", "<r2@x>")
    assert item.thread_key == "<r1@x>"


def test_only_the_first_500_references_are_kept(tmp_path: Path) -> None:
    ids = b" ".join(b"<r%d@x>" % n for n in range(501))

    item = parse(tmp_path, FROM + b"References: " + ids + b"\r\n\r\nhi")

    assert len(item.references) == 500
    assert item.references[-1] == "<r499@x>"


@pytest.mark.parametrize(
    "date",
    [
        b"Fri, 31 Dec 9999 23:00:00 -0500",
        b"not a date",
        b"Mon, 0 Dec 1 00:59:59 +0000",
    ],
)
def test_date_past_the_calendar_or_unreadable_gives_the_file_time(
    tmp_path: Path, date: bytes
) -> None:
    item = parse(tmp_path, FROM + b"Date: " + date + b"\r\n\r\nhi")

    assert item.received_at == FILE_TIME


def test_date_at_the_end_of_the_calendar_in_utc_is_kept(tmp_path: Path) -> None:
    item = parse(tmp_path, FROM + b"Date: Fri, 31 Dec 9999 23:59:59 +0000\r\n\r\nhi")

    assert item.received_at == datetime(9999, 12, 31, 23, 59, 59, tzinfo=UTC)


@pytest.mark.parametrize(
    "raw",
    [
        b"From: =?utf-8?b?Cg==?=\r\n\r\nhi",
        b"From: =?utf-8?q?a=0Ab?= <a@b.example>\r\n\r\nhi",
        b"From: <\r\n\r\nhi",
        b"From: 0@\r\n\r\nhi",
        b"From: =??Q??=\r\n\r\nhi",
    ],
)
def test_unreadable_from_gives_no_sender_and_keeps_the_raw_header(
    tmp_path: Path, raw: bytes
) -> None:
    item = parse(tmp_path, raw)

    assert item.sender == ""
    assert [name for name, _ in item.headers] == ["From"]


def test_unreadable_to_keeps_its_raw_text(tmp_path: Path) -> None:
    item = parse(tmp_path, FROM + b"To: =?utf-8?b?Cg==?=\r\n\r\nhi")

    assert ("To", "=?utf-8?b?Cg==?=") in item.headers
    assert item.sender == "a@b.example"


def test_nul_is_removed_from_every_text_field(tmp_path: Path) -> None:
    raw = (
        b"From: =?utf-8?b?AA==?= <a@b.example>\r\n"
        b"Subject: =?utf-8?b?cwBz?=\r\n"
        b"Content-Type: multipart/mixed; boundary=zz\r\n\r\n"
        b"--zz\r\nContent-Type: text/plain\r\n\r\nhi\x00there\r\n"
        b"--zz\r\nContent-Type: application/pdf\r\n"
        b'Content-Disposition: attachment; filename="=?utf-8?b?ZgBmLnBkZg==?="\r\n\r\nx\r\n'
        b"--zz--\r\n"
    )

    item = parse(tmp_path, raw)

    assert item.body == "hithere"
    assert item.subject == "ss"
    assert item.attachments[0].filename == "ff.pdf"
    assert all("\x00" not in value for _, value in item.headers)


def test_subject_is_cut_to_10000_characters(tmp_path: Path) -> None:
    item = parse(tmp_path, FROM + b"Subject: " + b"s" * 10_001 + b"\r\n\r\nhi")

    assert item.subject == "s" * 10_000


def test_sender_over_320_characters_is_dropped(tmp_path: Path) -> None:
    assert parse(tmp_path, b"From: " + b"a" * 400 + b"@b.example\r\n\r\nhi").sender == ""


def test_header_with_overlong_name_is_left_out(tmp_path: Path) -> None:
    item = parse(tmp_path, FROM + b"X-" + b"n" * 300 + b": v\r\nX-Ok: v\r\n\r\nhi")

    assert [name for name, _ in item.headers] == ["From", "X-Ok"]


def test_header_value_is_cut_to_100000_characters(tmp_path: Path) -> None:
    item = parse(tmp_path, FROM + b"X-Long: " + b"v" * 100_001 + b"\r\n\r\nhi")

    assert item.headers[1] == ("X-Long", "v" * 100_000)


def test_only_the_first_1000_headers_are_kept(tmp_path: Path) -> None:
    item = parse(tmp_path, FROM + b"X-H: v\r\n" * 1001 + b"\r\nhi")

    assert len(item.headers) == 1000
    assert item.headers[0][0] == "From"


def test_bytes_outside_utf8_never_reach_a_text_field(tmp_path: Path) -> None:
    item = parse(tmp_path, b"From: 0@\xc2\x80\r\nSubject: \xff\r\n\r\nhi")

    assert item.subject == "�"


def test_content_type_with_nul_falls_back_to_a_valid_type(tmp_path: Path) -> None:
    raw = (
        FROM + b"Content-Type:\x00 text/plain\r\n"
        b'Content-Disposition: attachment; filename="0"\r\n\r\nx'
    )

    (attachment,) = parse(tmp_path, raw).attachments

    assert "\x00" not in attachment.content_type


def attachments(count: int) -> bytes:
    parts = b"".join(
        b"--zz\r\nContent-Type: application/pdf\r\n"
        b"Content-Disposition: attachment; filename=f%d.pdf\r\n\r\nx\r\n" % n
        for n in range(count)
    )
    return b"Content-Type: multipart/mixed; boundary=zz\r\n\r\n" + parts + b"--zz--\r\n"


def test_only_the_first_200_attachments_are_kept(tmp_path: Path) -> None:
    item = parse(tmp_path, FROM + attachments(201))

    assert len(item.attachments) == 200
    assert item.attachments[-1].filename == "f199.pdf"


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("f" * 300 + ".pdf", "f" * 251 + ".pdf"),
        ("f" * 300 + "." + "e" * 20, ("f" * 300 + "." + "e" * 20)[:255]),
        ("f" * 300, "f" * 255),
        ("f" * 255, "f" * 255),
    ],
)
def test_long_filename_is_cut_keeping_a_short_extension(
    tmp_path: Path, name: str, expected: str
) -> None:
    raw = (
        FROM + b"Content-Type: application/pdf\r\n"
        b'Content-Disposition: attachment; filename="' + name.encode() + b'"\r\n\r\nx'
    )

    (attachment,) = parse(tmp_path, raw).attachments

    assert attachment.filename == expected


def test_content_type_is_cut_to_255_characters(tmp_path: Path) -> None:
    raw = (
        FROM + b"Content-Type: application/" + b"x" * 300 + b"\r\n"
        b'Content-Disposition: attachment; filename="a.bin"\r\n\r\nx'
    )

    (attachment,) = parse(tmp_path, raw).attachments

    assert len(attachment.content_type) == 255


def test_forwarded_email_with_unfoldable_headers_is_still_attached(tmp_path: Path) -> None:
    raw = (
        FROM + b"Content-Type: multipart/mixed; boundary=zz\r\n\r\n"
        b"--zz\r\nContent-Type: text/plain\r\n\r\nsee below\r\n"
        b"--zz\r\nContent-Type: message/rfc822\r\n\r\n"
        b"From: =?utf-8?b?Cg==?=\r\nSubject: inner\r\n\r\ninner body\r\n"
        b"--zz--\r\n"
    )

    item = parse(tmp_path, raw)

    (attachment,) = item.attachments
    assert attachment.filename == "attachment-1.eml"
    assert b"inner body" in attachment.content
    assert item.body == "see below"


def test_folder_rejects_a_file_without_headers_and_reads_the_rest_in_order(
    tmp_path: Path,
) -> None:
    (tmp_path / "a.eml").write_bytes(FROM + b"Message-ID: <a@x>\r\n\r\nhi")
    (tmp_path / "b.eml").write_bytes(b"")
    (tmp_path / "c.eml").write_bytes(FROM + b"Message-ID: <c@x>\r\n\r\nhi")

    events = list(FolderSource(tmp_path).fetch_new())

    assert [type(e) for e in events] == [InboundItem, SourceReject, InboundItem]
    assert events[1] == SourceReject(source="folder", external_id="b.eml", reason=MALFORMED_EMAIL)
    assert [e.external_id for e in events] == ["<a@x>", "b.eml", "<c@x>"]


MULTIPART = (
    FROM + b"Content-Type: multipart/mixed; boundary=zz\r\n\r\n"
    b"--zz\r\nContent-Type: text/plain\r\n\r\nhello\r\n"
    b"--zz\r\nContent-Type: application/pdf\r\n"
    b'Content-Disposition: attachment; filename="a.pdf"\r\n\r\nx\r\n'
    b"--zz\r\nContent-Type: message/rfc822\r\n\r\nFrom: c@d.example\r\n\r\ninner\r\n"
    b"--zz--\r\n"
)


def fail(error: type[Exception]) -> Callable[..., NoReturn]:
    def raise_it(*_args: object, **_kwargs: object) -> NoReturn:
        raise error("stdlib failure")

    return raise_it


@pytest.fixture
def parsed_first(monkeypatch: pytest.MonkeyPatch) -> Callable[[bytes], None]:
    """Parse `raw` now, so that methods patched afterwards fail only while reading parts."""

    def parse_now(raw: bytes) -> None:
        message = BytesParser(policy=email.policy.default).parsebytes(raw)
        monkeypatch.setattr(BytesParser, "parsebytes", lambda *_args, **_kwargs: message)

    return parse_now


@pytest.mark.parametrize("error", [IndexError, ValueError, TypeError, AssertionError, NameError])
def test_unreadable_content_types_give_a_default_type(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    parsed_first: Callable[[bytes], None],
    error: type[Exception],
) -> None:
    parsed_first(MULTIPART)
    monkeypatch.setattr(EmailMessage, "get_content_type", fail(error))

    item = parse(tmp_path, MULTIPART)

    assert set(item.part_types) == {"text/plain"}


def test_unreadable_disposition_and_file_name_keep_every_part_as_a_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, parsed_first: Callable[[bytes], None]
) -> None:
    parsed_first(MULTIPART)
    monkeypatch.setattr(EmailMessage, "get_content_disposition", fail(ValueError))
    monkeypatch.setattr(EmailMessage, "get_filename", fail(IndexError))

    item = parse(tmp_path, MULTIPART)

    assert [a.filename for a in item.attachments] == [
        "attachment-1.txt",
        "attachment-2.pdf",
        "attachment-3.eml",
    ]


def test_file_part_with_a_broken_file_name_parameter_is_kept(tmp_path: Path) -> None:
    raw = (
        FROM + b"Auto-Submitted: auto-generated\r\n"
        b"Content-Type: multipart/mixed; boundary=zz\r\n\r\n"
        b"--zz\r\nContent-Type: text/plain\r\n\r\nhello\r\n"
        b"--zz\r\nContent-Type: application/pdf\r\n"
        b"Content-Disposition: inline; filename*0*=utf-8''report; filename*1*=.pdf; filename*\r\n"
        b"\r\nPDF\r\n--zz--\r\n"
    )

    (attachment,) = parse(tmp_path, raw).attachments

    assert attachment.content == b"PDF"
    assert attachment.filename in {"report.pdf", "attachment-1.pdf"}


def test_unreadable_file_name_gives_a_generated_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, parsed_first: Callable[[bytes], None]
) -> None:
    raw = (
        FROM + b"Content-Type: application/pdf\r\n"
        b'Content-Disposition: attachment; filename="a.pdf"\r\n\r\nx'
    )
    parsed_first(raw)
    monkeypatch.setattr(EmailMessage, "get_filename", fail(IndexError))

    (attachment,) = parse(tmp_path, raw).attachments

    assert attachment.filename == "attachment-1.pdf"


def test_unreadable_payload_gives_empty_content_and_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, parsed_first: Callable[[bytes], None]
) -> None:
    parsed_first(MULTIPART)
    monkeypatch.setattr(EmailMessage, "get_payload", fail(ValueError))
    monkeypatch.setattr(EmailMessage, "is_multipart", lambda _self: False)
    monkeypatch.setattr(EmailMessage, "get_content", fail(LookupError))

    item = parse(tmp_path, MULTIPART)

    assert item.body == ""
    assert item.attachments == ()


def test_unreadable_attachment_payload_gives_empty_content(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, parsed_first: Callable[[bytes], None]
) -> None:
    raw = (
        FROM + b"Content-Type: application/pdf\r\n"
        b'Content-Disposition: attachment; filename="a.pdf"\r\n\r\nx'
    )
    parsed_first(raw)
    monkeypatch.setattr(EmailMessage, "get_payload", fail(ValueError))

    (attachment,) = parse(tmp_path, raw).attachments

    assert attachment.content == b""


def test_unreadable_body_parts_give_an_empty_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, parsed_first: Callable[[bytes], None]
) -> None:
    raw = (
        FROM + b"Content-Type: multipart/related; boundary=zz; start=x\r\n\r\n"
        b"--zz\r\nContent-Type: text/plain\r\n\r\nhello\r\n--zz--\r\n"
    )
    parsed_first(raw)
    monkeypatch.setattr(EmailMessage, "get_param", fail(IndexError))

    assert parse(tmp_path, raw).body == ""


def test_a_part_that_cannot_be_folded_is_written_with_the_legacy_policy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = Message.as_bytes

    def as_bytes(self: Message, unixfrom: bool = False, policy: Policy | None = None) -> bytes:
        if policy is not email.policy.compat32:
            raise ValueError("stdlib failure")
        return real(self, unixfrom, policy)

    monkeypatch.setattr(Message, "as_bytes", as_bytes)

    attachment = parse(tmp_path, MULTIPART).attachments[-1]

    assert b"inner" in attachment.content


def test_a_part_that_cannot_be_written_at_all_gives_empty_content(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Message, "as_bytes", fail(ValueError))

    assert parse(tmp_path, MULTIPART).attachments[-1].content == b""


@pytest.mark.parametrize(
    "header",
    [b"Content-Type: ;a\x80*", b"Cc: multipart/=@[ ", b"From: multipart/=@["],
)
def test_a_header_the_parser_itself_cannot_read_keeps_its_raw_text(
    tmp_path: Path, header: bytes
) -> None:
    raw = FROM + header + b"\r\n\r\nbody\r\n"

    item = parse(tmp_path, raw)

    assert item.body == "body\n"
    assert len(item.headers) == 2


def test_lone_surrogates_outside_the_parser_range_become_replacement_characters() -> None:
    assert "\ud800" not in _as_text("a\ud800b")
    assert _as_text("a\ud800b").startswith("a")
