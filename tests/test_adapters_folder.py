"""FolderSource: a folder of .eml files to InboundItems, unit tests."""

from collections.abc import Callable
from datetime import UTC, datetime
from email.message import EmailMessage
from pathlib import Path

import pytest

from mca_intake.adapters import FolderSource, InboundItem, MalformedEmailError
from mca_intake.adapters.base import SourceReject
from mca_intake.adapters.folder import parse_eml
from mca_intake.errors import IntakeError

ROOT_ID = "<CAJ7kd9Xq3@mail.gmail.com>"
PDF = b"%PDF-1.7 synthetic statement"

WriteMessage = Callable[..., Path]


def make_email(**headers: str) -> EmailMessage:
    message = EmailMessage()
    message["From"] = headers.pop("From", "Mike Castillo <mike@summitbridgefunding.example>")
    message["To"] = "submissions@harborlinecapital.example"
    message["Date"] = headers.pop("Date", "Tue, 01 Dec 2026 10:12:37 -0500")
    message["Subject"] = headers.pop("Subject", "New Submission")
    for name, value in headers.items():
        message[name.replace("_", "-")] = value
    message.set_content("Hi team,\nNew deal attached.\n")
    return message


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    return tmp_path


@pytest.fixture
def write_message(folder: Path) -> WriteMessage:
    def write(name: str, message: EmailMessage | bytes) -> Path:
        path = folder / name
        path.write_bytes(message if isinstance(message, bytes) else message.as_bytes())
        return path

    return write


def read_one(folder: Path) -> InboundItem:
    items = list(FolderSource(folder).fetch_new())
    assert len(items) == 1
    assert isinstance(items[0], InboundItem)
    return items[0]


def test_message_id_is_trimmed_and_keeps_angle_brackets(
    folder: Path, write_message: WriteMessage
) -> None:
    raw = (
        make_email()
        .as_bytes()
        .replace(b"Subject:", b"Message-ID:\n <CAJ7kd9Xq3vR@Mail.Gmail.com> \nSubject:", 1)
    )
    write_message("a.eml", raw)

    assert read_one(folder).message_id == "<CAJ7kd9Xq3vR@Mail.Gmail.com>"


def test_missing_subject_is_empty(folder: Path, write_message: WriteMessage) -> None:
    message = make_email()
    del message["Subject"]
    write_message("a.eml", message)

    assert read_one(folder).subject == ""


def test_received_at_without_zone_is_utc(folder: Path, write_message: WriteMessage) -> None:
    write_message("a.eml", make_email(Date="Tue, 01 Dec 2026 10:12:37 -0000"))

    assert read_one(folder).received_at == datetime(2026, 12, 1, 10, 12, 37, tzinfo=UTC)


def test_body_with_unknown_charset_falls_back_to_utf8(
    folder: Path, write_message: WriteMessage
) -> None:
    raw = (
        b"From: mike@summitbridgefunding.example\n"
        b"Message-ID: <a@x>\n"
        b'Content-Type: text/plain; charset="x-bogus"\n'
        b"Content-Transfer-Encoding: 8bit\n\n"
        b"Nov statement \xff attached\n"
    )
    write_message("a.eml", raw)

    assert read_one(folder).body == "Nov statement \ufffd attached\n"


def test_body_falls_back_to_html_without_tags(folder: Path, write_message: WriteMessage) -> None:
    message = make_email()
    message.set_content(
        "<html><head><style>p {color: red}</style></head><body>"
        "<div>Hi team,</div><div>Nov statement hasn&#x27;t posted<br>yet</div>"
        "<script>alert(1)</script></body></html>",
        subtype="html",
    )
    write_message("a.eml", message)

    assert read_one(folder).body == "Hi team,\nNov statement hasn't posted\nyet"


def related_email(start: str = "") -> bytes:
    start_param = f'; start="{start}"' if start else ""
    return (
        b"From: mike@summitbridgefunding.example\n"
        b"Message-ID: <rel@x>\n"
        b'Content-Type: multipart/related; boundary="B"' + start_param.encode() + b"\n\n"
        b"--B\nContent-Type: text/html\nContent-ID: <root@x>\n\n<p>HTML root</p>\n"
        b"--B\nContent-Type: text/plain\nContent-ID: <res@x>\n\nresource text\n"
        b"--B--\n"
    )


def test_related_body_comes_from_its_root(folder: Path, write_message: WriteMessage) -> None:
    write_message("a.eml", related_email())

    assert read_one(folder).body == "HTML root"


def test_related_root_follows_start_parameter(folder: Path, write_message: WriteMessage) -> None:
    write_message("a.eml", related_email(start="<res@x>"))

    assert read_one(folder).body == "resource text"


def html_email(html: str) -> EmailMessage:
    message = make_email()
    message.set_content(html, subtype="html")
    return message


def test_html_body_survives_omitted_head_end_tag(folder: Path, write_message: WriteMessage) -> None:
    write_message("a.eml", html_email("<html><head><title>T</title><body>Need 50000</body></html>"))

    assert read_one(folder).body == "Need 50000"


def test_html_block_end_tag_separates_values(folder: Path, write_message: WriteMessage) -> None:
    write_message("a.eml", html_email("<p>100</p>200"))

    assert read_one(folder).body == "100\n200"


def test_attachment_without_name_gets_generated_name(
    folder: Path, write_message: WriteMessage
) -> None:
    message = make_email()
    message.add_attachment(PDF, maintype="application", subtype="pdf", filename="App.pdf")
    message.add_attachment(PDF, maintype="application", subtype="pdf")
    message.add_attachment(b"\x00", maintype="application", subtype="x-unknown-type")
    write_message("a.eml", message)

    names = [a.filename for a in read_one(folder).attachments]

    assert names == ["App.pdf", "attachment-2.pdf", "attachment-3.bin"]


def test_missing_folder_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        FolderSource(tmp_path / "missing")


@pytest.mark.parametrize("content", [b"", b"\x00\x01 just some bytes\n"])
def test_file_without_headers_is_rejected_with_its_name(
    folder: Path, write_message: WriteMessage, content: bytes
) -> None:
    write_message("broken.eml", content)
    write_message("ok.eml", make_email(Message_ID=ROOT_ID))

    rejected, item = list(FolderSource(folder).fetch_new())
    assert rejected == SourceReject(
        source="folder", external_id="broken.eml", reason="malformed_email"
    )
    assert isinstance(item, InboundItem)
    with pytest.raises(MalformedEmailError, match=r"broken\.eml") as error:
        parse_eml(folder / "broken.eml", source="folder")
    assert isinstance(error.value, IntakeError)
