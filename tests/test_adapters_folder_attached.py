"""Attached emails keep their bytes; a report's returned email is not an attachment."""

import hashlib
import json
from email import policy
from email.message import Message
from email.parser import BytesParser
from pathlib import Path

import pytest

from mca_intake.adapters import folder
from mca_intake.adapters.base import InboundItem
from mca_intake.adapters.folder import (
    _entity_body,
    _multipart_pieces,
    _raw_attached_emails,
    parse_eml,
)

FIXTURES = Path(__file__).parent / "fixtures" / "filter"
FROM = b"From: a@b.example\r\nMessage-ID: <outer@b.example>\r\n"
INNER = (
    b"subject: Inner\r\nFrom:   c@d.example\r\nX-Folded: one\r\n  two\r\n"
    b"Message-ID: <inner@d.example>\r\n\r\ninner body\r\n"
)


def parse(tmp_path: Path, raw: bytes) -> InboundItem:
    path = tmp_path / "a.eml"
    path.write_bytes(raw)
    return parse_eml(path, source="folder")


def forwarded(inner: bytes, newline: bytes = b"\r\n") -> bytes:
    raw = (
        FROM + b"Content-Type: multipart/mixed; boundary=zz\r\n\r\n"
        b"--zz\r\nContent-Type: text/plain\r\n\r\nsee below\r\n"
        b"--zz\r\nContent-Type: message/rfc822\r\n\r\n" + inner + b"\r\n--zz--\r\n"
    )
    return raw.replace(b"\r\n", newline)


def expected_sha256(case: str, position: int) -> str:
    data = json.loads((FIXTURES / case / "expected.json").read_text())
    rows = data["db"]["inbound_attachments"]["added"]
    return str(next(row["sha256"] for row in rows if row["position"] == position))


@pytest.mark.parametrize("newline", [b"\r\n", b"\n"])
def test_attached_email_is_its_bytes_in_the_file(tmp_path: Path, newline: bytes) -> None:
    inner = INNER.replace(b"\r\n", newline)

    (attachment,) = parse(tmp_path, forwarded(inner, newline)).attachments

    assert attachment.content == inner


def test_attached_email_keeps_its_trailing_blank_lines(tmp_path: Path) -> None:
    inner = INNER + b"\r\n\r\n"

    (attachment,) = parse(tmp_path, forwarded(inner)).attachments

    assert attachment.content == inner


def test_forwarded_fixture_matches_its_expected_sha256() -> None:
    item = parse_eml(FIXTURES / "05" / "01_forwarded_as_attachment.eml", source="folder")

    (attachment,) = item.attachments

    assert hashlib.sha256(attachment.content).hexdigest() == expected_sha256("05", 0)


@pytest.mark.parametrize(
    ("case", "name"), [("09", "01_bounce_no_report_type.eml"), ("10", "01_bounce_nested.eml")]
)
def test_bounce_fixtures_have_no_attachments(case: str, name: str) -> None:
    assert parse_eml(FIXTURES / case / name, source="folder").attachments == ()


def test_attached_email_keeps_its_bytes_when_it_cannot_be_written_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*_args: object, **_kwargs: object) -> bytes:
        raise ValueError("stdlib failure")

    monkeypatch.setattr(Message, "as_bytes", fail)

    (attachment,) = parse(tmp_path, forwarded(INNER)).attachments

    assert attachment.content == INNER


def test_attached_email_not_found_in_the_file_is_written_out_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(folder, "_multipart_pieces", lambda *_args: [])

    (attachment,) = parse(tmp_path, forwarded(INNER)).attachments

    assert b"inner body" in attachment.content
    assert attachment.content != INNER


def report(*parts: bytes) -> bytes:
    body = b"".join(b"--rr\r\n" + part + b"\r\n" for part in parts)
    return b"Content-Type: multipart/report; boundary=rr\r\n\r\n" + body + b"--rr--\r\n"


RETURNED = [
    b"Content-Type: message/rfc822\r\n\r\n" + INNER,
    b"Content-Type: message/global\r\n\r\n" + INNER,
    b"Content-Type: text/rfc822-headers\r\nContent-Disposition: attachment\r\n\r\n"
    b"From: c@d.example\r\n",
    b"Content-Type: message/global-headers\r\nContent-Disposition: attachment; filename=h\r\n"
    b"\r\nFrom: c@d.example\r\n",
]


@pytest.mark.parametrize("returned", RETURNED)
def test_returned_email_in_report_is_not_an_attachment(tmp_path: Path, returned: bytes) -> None:
    raw = FROM + report(b"Content-Type: text/plain\r\n\r\nnot delivered", returned)

    item = parse(tmp_path, raw)

    assert item.attachments == ()
    assert item.body.startswith("not delivered")


def test_returned_email_in_nested_report_is_not_an_attachment(tmp_path: Path) -> None:
    inner_report = report(
        b"Content-Type: multipart/mixed; boundary=mm\r\n\r\n--mm\r\n" + RETURNED[0] + b"\r\n--mm--"
    )
    raw = (
        FROM + b"Content-Type: multipart/mixed; boundary=oo\r\n\r\n"
        b"--oo\r\nContent-Type: text/plain\r\n\r\nhi\r\n--oo\r\n" + inner_report + b"\r\n--oo--\r\n"
    )

    assert parse(tmp_path, raw).attachments == ()


def test_file_in_report_and_email_outside_it_stay_attachments(tmp_path: Path) -> None:
    pdf = b'Content-Type: application/pdf\r\nContent-Disposition: attachment; filename="a.pdf"'
    raw = (
        FROM + b"Content-Type: multipart/mixed; boundary=oo\r\n\r\n"
        b"--oo\r\n" + report(pdf + b"\r\n\r\nx", RETURNED[0]) + b"\r\n"
        b"--oo\r\n" + RETURNED[0] + b"\r\n--oo--\r\n"
    )

    attachments = parse(tmp_path, raw).attachments

    assert [a.content_type for a in attachments] == ["application/pdf", "message/rfc822"]
    assert attachments[1].content == INNER


def test_entity_body_follows_the_blank_line_or_the_first_non_header_line() -> None:
    assert _entity_body(b"A: 1\r\n folded\r\n\r\nbody\r\n") == b"body\r\n"
    assert _entity_body(b"A: 1\nnot a header\nbody") == b"not a header\nbody"
    assert _entity_body(b"A: 1\r\n") == b""


def test_multipart_pieces_cut_preamble_epilogue_and_line_before_delimiter() -> None:
    body = b"preamble\r\n--b\r\none\r\n--b \t\r\ntwo\n\n--b--\r\nepilogue\r\n--b\r\nlate\r\n"

    assert _multipart_pieces(body, b"b") == [b"one", b"two\n"]


def test_multipart_pieces_without_close_delimiter_keep_the_last_piece() -> None:
    assert _multipart_pieces(b"--b\r\none\r\n--b\r\ntwo\r\n", b"b") == [b"one", b"two\r\n"]


def test_multipart_pieces_keep_an_empty_piece() -> None:
    assert _multipart_pieces(b"--b\r\n\r\n--b\r\nx\r\n--b--", b"b") == [b"", b"x"]


@pytest.mark.parametrize("body", [b"--b\r\n--b\r\nx\r\n--b--", b"--b\r\n--b--\r\nx\r\n"])
def test_multipart_pieces_of_consecutive_delimiters_are_unknown(body: bytes) -> None:
    assert _multipart_pieces(body, b"b") is None


def test_attached_email_after_consecutive_delimiters_is_written_out_again(
    tmp_path: Path,
) -> None:
    raw = FROM + (
        b"Content-Type: multipart/mixed; boundary=zz\r\n\r\n--zz\r\n--zz--\r\n"
        b"Content-Type: message/rfc822\r\n\r\nFrom: c@d.example\r\n\r\nvaluable\r\n"
    )

    (attachment,) = parse(tmp_path, raw).attachments

    assert b"valuable" in attachment.content


def test_raw_search_stops_without_a_usable_boundary() -> None:
    raw = FROM + b"Content-Type: multipart/mixed\r\n\r\nno boundary\r\n"
    message = BytesParser(policy=policy.default).parsebytes(raw)

    assert list(_raw_attached_emails(message, raw)) == []


def test_boundary_of_a_non_multipart_part_does_not_split_it(tmp_path: Path) -> None:
    raw = FROM + (
        b"Content-Type: multipart/mixed; boundary=zz\r\n\r\n"
        b"--zz\r\nContent-Type: message/global; boundary=z\r\n\r\n"
        b"Content-Type: message/rfc822\r\n\r\n--z\r\nFAKE\r\n--z--\r\n"
        b"\r\n--zz--\r\n"
    )

    (attachment,) = parse(tmp_path, raw).attachments

    assert attachment.content != b"FAKE"
    assert b"--z" in attachment.content
