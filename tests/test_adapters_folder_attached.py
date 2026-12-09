"""Attached emails keep their bytes; a report's returned email is not an attachment."""

from pathlib import Path

import pytest

from factories import parse
from mca_intake.adapters import folder
from mca_intake.adapters.folder import (
    _entity_body,
    _multipart_pieces,
)

FROM = b"From: a@b.example\r\nMessage-ID: <outer@b.example>\r\n"
INNER = (
    b"subject: Inner\r\nFrom:   c@d.example\r\nX-Folded: one\r\n  two\r\n"
    b"Message-ID: <inner@d.example>\r\n\r\ninner body\r\n"
)


def forwarded(inner: bytes, newline: bytes = b"\r\n") -> bytes:
    raw = (
        FROM + b"Content-Type: multipart/mixed; boundary=zz\r\n\r\n"
        b"--zz\r\nContent-Type: text/plain\r\n\r\nsee below\r\n"
        b"--zz\r\nContent-Type: message/rfc822\r\n\r\n" + inner + b"\r\n--zz--\r\n"
    )
    return raw.replace(b"\r\n", newline)


def test_attached_email_not_found_in_the_file_is_written_out_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(folder, "_multipart_pieces", lambda *_args: [])

    (attachment,) = parse(tmp_path, forwarded(INNER)).attachments

    assert b"inner body" in attachment.content
    assert attachment.content != INNER


def test_entity_body_follows_the_blank_line_or_the_first_non_header_line() -> None:
    assert _entity_body(b"A: 1\r\n folded\r\n\r\nbody\r\n") == b"body\r\n"
    assert _entity_body(b"A: 1\nnot a header\nbody") == b"not a header\nbody"
    assert _entity_body(b"A: 1\r\n") == b""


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
