"""FolderSource: a folder of .eml files to InboundItems, one test per rule."""

import hashlib
import os
from collections.abc import Callable
from datetime import UTC, datetime
from email.message import EmailMessage
from pathlib import Path

import pytest

from mca_intake.adapters import FolderSource, InboundItem, MalformedEmailError, Source
from mca_intake.adapters.base import SourceReject
from mca_intake.adapters.folder import parse_eml, thread_key
from mca_intake.errors import IntakeError

ROOT_ID = "<CAJ7kd9Xq3@mail.gmail.com>"
OUR_ID = "<CAKw2Rp8sJ5@mail.gmail.com>"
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


# 1. Only *.eml of the folder itself, ordered by file name.
def test_reads_only_eml_files_sorted_by_name(folder: Path, write_message: WriteMessage) -> None:
    write_message("b.eml", make_email(Message_ID="<b@x>"))
    write_message("a.eml", make_email(Message_ID="<a@x>"))
    (folder / "notes.txt").write_text("not an email")
    (folder / "_thread").mkdir()
    write_message("_thread/outbound.eml", make_email(Message_ID="<ours@x>"))
    (folder / "dir.eml").mkdir()

    ids = [item.external_id for item in FolderSource(folder).fetch_new()]

    assert ids == ["<a@x>", "<b@x>"]


# 2. No state: every call returns every email.
def test_fetch_new_returns_same_items_on_every_call(
    folder: Path, write_message: WriteMessage
) -> None:
    write_message("a.eml", make_email(Message_ID="<a@x>"))
    source = FolderSource(folder)

    assert list(source.fetch_new()) == list(source.fetch_new())


# 3. Message-ID without whitespace, in angle brackets, case kept.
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


# 4. external_id is the Message-ID.
def test_external_id_is_message_id(folder: Path, write_message: WriteMessage) -> None:
    write_message("a.eml", make_email(Message_ID=ROOT_ID))

    assert read_one(folder).external_id == ROOT_ID


# 5. No Message-ID: sha256 of the file bytes, stable across reads.
def test_missing_message_id_gives_stable_content_hash_id(
    folder: Path, write_message: WriteMessage
) -> None:
    path = write_message("a.eml", make_email())

    first = read_one(folder)
    second = read_one(folder)

    assert first.message_id is None
    assert first.external_id == "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()
    assert second.external_id == first.external_id


def test_empty_message_id_counts_as_missing(folder: Path, write_message: WriteMessage) -> None:
    write_message(
        "a.eml", make_email().as_bytes().replace(b"Subject:", b"Message-ID: \nSubject:", 1)
    )

    item = read_one(folder)

    assert item.message_id is None
    assert item.external_id.startswith("sha256:")


# 6. References in order without duplicates; In-Reply-To takes the first id.
def test_references_are_kept_in_order_without_duplicates(
    folder: Path, write_message: WriteMessage
) -> None:
    folded = f"References: {ROOT_ID}\n {OUR_ID}\n\t{ROOT_ID}\nSubject:".encode()
    write_message("a.eml", make_email().as_bytes().replace(b"Subject:", folded, 1))

    assert read_one(folder).references == (ROOT_ID, OUR_ID)


def test_in_reply_to_takes_first_message_id(folder: Path, write_message: WriteMessage) -> None:
    write_message("a.eml", make_email(In_Reply_To=f"{OUR_ID} {ROOT_ID}"))

    assert read_one(folder).in_reply_to == OUR_ID


def test_missing_reply_headers_are_empty(folder: Path, write_message: WriteMessage) -> None:
    write_message("a.eml", make_email())

    item = read_one(folder)

    assert item.in_reply_to is None
    assert item.references == ()


# 7. thread_key: first reference, else In-Reply-To, else own id.
def test_thread_key_is_first_reference(folder: Path, write_message: WriteMessage) -> None:
    write_message(
        "a.eml",
        make_email(Message_ID="<r@x>", In_Reply_To=OUR_ID, References=f"{ROOT_ID} {OUR_ID}"),
    )

    assert read_one(folder).thread_key == ROOT_ID


def test_thread_key_falls_back_to_in_reply_to(folder: Path, write_message: WriteMessage) -> None:
    write_message("a.eml", make_email(Message_ID="<r@x>", In_Reply_To=OUR_ID))

    assert read_one(folder).thread_key == OUR_ID


def test_thread_key_is_own_id_for_new_thread(folder: Path, write_message: WriteMessage) -> None:
    write_message("a.eml", make_email(Message_ID=ROOT_ID))

    assert read_one(folder).thread_key == ROOT_ID


def test_thread_key_rule_as_a_function() -> None:
    assert thread_key((ROOT_ID, OUR_ID), OUR_ID, "<own@x>") == ROOT_ID
    assert thread_key((), OUR_ID, "<own@x>") == OUR_ID
    assert thread_key((), None, "sha256:ab") == "sha256:ab"


# 8. Subject decoded from RFC 2047.
def test_subject_is_decoded(folder: Path, write_message: WriteMessage) -> None:
    raw = (
        make_email()
        .as_bytes()
        .replace(
            b"Subject: New Submission", b"Subject: =?UTF-8?B?0JfQsNGP0LLQutCwIOKAlCBEZWxp?=", 1
        )
    )
    write_message("a.eml", raw)

    assert read_one(folder).subject == "Заявка — Deli"


def test_missing_subject_is_empty(folder: Path, write_message: WriteMessage) -> None:
    message = make_email()
    del message["Subject"]
    write_message("a.eml", message)

    assert read_one(folder).subject == ""


# 9. Sender is the From address, lowercased, without the name.
def test_sender_is_lowercased_address_without_name(
    folder: Path, write_message: WriteMessage
) -> None:
    write_message("a.eml", make_email(From="Mike Castillo <Mike@SummitBridgeFunding.example>"))

    assert read_one(folder).sender == "mike@summitbridgefunding.example"


def test_sender_is_empty_without_from_address(folder: Path, write_message: WriteMessage) -> None:
    raw = (
        make_email()
        .as_bytes()
        .replace(b"From: Mike Castillo <mike@summitbridgefunding.example>", b"From: local user", 1)
    )
    write_message("a.eml", raw)

    assert read_one(folder).sender == ""


# 10. received_at from Date in UTC, else the file mtime.
def test_received_at_comes_from_date_header_in_utc(
    folder: Path, write_message: WriteMessage
) -> None:
    write_message("a.eml", make_email(Date="Tue, 01 Dec 2026 10:12:37 -0500"))

    received_at = read_one(folder).received_at

    assert received_at == datetime(2026, 12, 1, 15, 12, 37, tzinfo=UTC)
    assert received_at.tzinfo is UTC


def test_received_at_without_zone_is_utc(folder: Path, write_message: WriteMessage) -> None:
    write_message("a.eml", make_email(Date="Tue, 01 Dec 2026 10:12:37 -0000"))

    assert read_one(folder).received_at == datetime(2026, 12, 1, 10, 12, 37, tzinfo=UTC)


@pytest.mark.parametrize("date", ["not a date", None])
def test_received_at_falls_back_to_file_mtime(
    folder: Path, write_message: WriteMessage, date: str | None
) -> None:
    message = make_email(Date=date or "x")
    if date is None:
        del message["Date"]
    path = write_message("a.eml", message)
    mtime = datetime(2026, 12, 2, 9, 5, 44, tzinfo=UTC).timestamp()
    os.utime(path, (mtime, mtime))

    assert read_one(folder).received_at == datetime(2026, 12, 2, 9, 5, 44, tzinfo=UTC)


# 11. Body: text/plain first, else text from HTML.
def test_body_prefers_text_plain(folder: Path, write_message: WriteMessage) -> None:
    message = make_email()
    message.add_alternative("<p>HTML version</p>", subtype="html")
    write_message("a.eml", message)

    assert read_one(folder).body == "Hi team,\nNew deal attached.\n"


def test_body_is_decoded_by_its_charset(folder: Path, write_message: WriteMessage) -> None:
    message = make_email()
    message.set_content("Выписка за ноябрь\n", charset="windows-1251", cte="8bit")
    raw = message.as_bytes()
    assert "Выписка".encode("windows-1251") in raw
    write_message("a.eml", raw)

    assert read_one(folder).body == "Выписка за ноябрь\n"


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


def test_body_line_endings_are_normalized(folder: Path, write_message: WriteMessage) -> None:
    write_message("a.eml", make_email().as_bytes().replace(b"\n", b"\r\n"))

    assert read_one(folder).body == "Hi team,\nNew deal attached.\n"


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


def test_named_inline_text_part_is_not_the_body(folder: Path, write_message: WriteMessage) -> None:
    message = make_email()
    message.set_content("<p>HTML body</p>", subtype="html")
    message.add_attachment("notes", filename="notes.txt", disposition="inline")
    write_message("a.eml", message)

    item = read_one(folder)

    assert item.body == "HTML body"
    assert [a.filename for a in item.attachments] == ["notes.txt"]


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


def test_body_is_empty_without_text_parts(folder: Path, write_message: WriteMessage) -> None:
    message = make_email()
    message.set_content(PDF, maintype="application", subtype="pdf")
    write_message("a.eml", message)

    assert read_one(folder).body == ""


# 12. Attachments: name, type, size, sha256; names decoded.
def test_attachment_has_name_type_size_and_sha256(
    folder: Path, write_message: WriteMessage
) -> None:
    message = make_email()
    message.add_attachment(PDF, maintype="application", subtype="pdf", filename="App.pdf")
    write_message("a.eml", message)

    (attachment,) = read_one(folder).attachments

    assert attachment.filename == "App.pdf"
    assert attachment.content_type == "application/pdf"
    assert attachment.size == len(PDF)
    assert attachment.sha256 == hashlib.sha256(PDF).hexdigest()
    assert attachment.content == PDF


def test_attachment_filename_is_decoded(folder: Path, write_message: WriteMessage) -> None:
    message = make_email()
    message.add_attachment(
        PDF, maintype="application", subtype="pdf", filename="Выписка ноябрь.pdf"
    )
    raw = message.as_bytes()
    assert "Выписка".encode() not in raw  # the header carries the name encoded (RFC 2231)
    write_message("a.eml", raw)

    assert read_one(folder).attachments[0].filename == "Выписка ноябрь.pdf"


def test_inline_part_with_filename_is_attachment(folder: Path, write_message: WriteMessage) -> None:
    message = make_email()
    message.add_attachment(
        b"\x89PNG", maintype="image", subtype="png", filename="logo.png", disposition="inline"
    )
    write_message("a.eml", message)

    assert [a.filename for a in read_one(folder).attachments] == ["logo.png"]


# 13. No name: attachment-<N> with an extension from the type.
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


# 14. A forwarded email is one .eml attachment, not unpacked.
def test_forwarded_message_is_one_eml_attachment(folder: Path, write_message: WriteMessage) -> None:
    forwarded = make_email(Message_ID="<fwd@x>", Subject="Original")
    forwarded.add_attachment(PDF, maintype="application", subtype="pdf", filename="Inner.pdf")
    message = make_email(Message_ID="<outer@x>")
    message.add_attachment(forwarded)
    write_message("a.eml", message)

    (attachment,) = read_one(folder).attachments

    assert attachment.content_type == "message/rfc822"
    assert attachment.filename == "attachment-1.eml"
    assert b"Message-ID: <fwd@x>" in attachment.content


def test_container_sent_as_file_is_one_attachment(
    folder: Path, write_message: WriteMessage
) -> None:
    bundle = EmailMessage()
    bundle.set_content("<p>Saved page</p>", subtype="html")
    bundle.add_related(b"\x89PNG", maintype="image", subtype="png", cid="<logo@x>")
    bundle["Content-Disposition"] = 'attachment; filename="bundle.mht"'
    message = make_email()
    message.make_mixed()
    message.attach(bundle)
    write_message("a.eml", message)

    item = read_one(folder)

    (attachment,) = item.attachments
    assert attachment.filename == "bundle.mht"
    assert attachment.content_type == "multipart/related"
    assert b"Saved page" in attachment.content
    assert b"Content-ID: <logo@x>" in attachment.content
    assert item.body == "Hi team,\nNew deal attached.\n"


# 15. All top-level headers kept in order, for the noise filter.
def test_auto_reply_headers_are_kept(folder: Path, write_message: WriteMessage) -> None:
    write_message(
        "a.eml",
        make_email(Auto_Submitted="auto-replied", Precedence="bulk", X_Autoreply="yes"),
    )

    headers = read_one(folder).headers

    assert headers[:4] == (
        ("From", "Mike Castillo <mike@summitbridgefunding.example>"),
        ("To", "submissions@harborlinecapital.example"),
        ("Date", "Tue, 01 Dec 2026 10:12:37 -0500"),
        ("Subject", "New Submission"),
    )
    assert ("Auto-Submitted", "auto-replied") in headers
    assert ("Precedence", "bulk") in headers
    assert ("X-Autoreply", "yes") in headers


def test_header_values_are_decoded(folder: Path, write_message: WriteMessage) -> None:
    encoded = b"X-Broker-Note: =?UTF-8?B?0JfQsNGP0LLQutCwIOKAlCBEZWxp?=\nSubject:"
    write_message("a.eml", make_email().as_bytes().replace(b"Subject:", encoded, 1))

    assert ("X-Broker-Note", "Заявка — Deli") in read_one(folder).headers


# 16. A Source named "folder"; a missing folder is an error.
def test_folder_source_satisfies_source_protocol(folder: Path, write_message: WriteMessage) -> None:
    write_message("a.eml", make_email())
    source = FolderSource(folder)

    assert isinstance(source, Source)
    assert source.name == "folder"
    assert read_one(folder).source == "folder"


def test_missing_folder_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        FolderSource(tmp_path / "missing")


# 17. A file that is not an email is rejected by name, and the read goes on.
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


# Submission, auto-reply and reply of one thread share its thread_key.
def test_thread_of_submission_auto_reply_and_reply_shares_thread_key(
    folder: Path, write_message: WriteMessage
) -> None:
    write_message("01_submission.eml", make_email(Message_ID=ROOT_ID))
    references = f"{ROOT_ID} {OUR_ID}"
    write_message(
        "02_auto_reply.eml",
        make_email(
            Message_ID="<auto@x>",
            Subject="Out of office until Dec 4",
            In_Reply_To=OUR_ID,
            References=references,
        ),
    )
    write_message(
        "03_reply.eml",
        make_email(Message_ID="<reply@x>", In_Reply_To=OUR_ID, References=references),
    )

    keys = {
        item.thread_key
        for item in FolderSource(folder).fetch_new()
        if isinstance(item, InboundItem)
    }

    assert keys == {ROOT_ID}


DSN_WITHOUT_REPORT_TYPE = b"""From: MAILER-DAEMON@mx.harborlinecapital.example
To: submissions@harborlinecapital.example
Date: Wed, 02 Dec 2026 09:05:44 -0500
Message-ID: <dsn-1@mx.harborlinecapital.example>
Subject: Undelivered Mail Returned to Sender
Auto-Submitted: auto-replied
MIME-Version: 1.0
Content-Type: multipart/report; boundary="b1"

--b1
Content-Type: text/plain

Your message could not be delivered.
--b1
Content-Type: Message/Delivery-Status

Reporting-MTA: dns; mx.harborlinecapital.example

Final-Recipient: rfc822; mike@summitbridgefunding.example
Action: failed
Status: 5.1.1
--b1--
"""


def test_part_types_list_every_part_depth_first_in_lowercase(
    folder: Path, write_message: WriteMessage
) -> None:
    write_message("dsn.eml", DSN_WITHOUT_REPORT_TYPE)

    part_types = read_one(folder).part_types

    assert part_types[:3] == ("multipart/report", "text/plain", "message/delivery-status")


def test_single_part_email_has_its_own_type_only(folder: Path, write_message: WriteMessage) -> None:
    write_message("a.eml", make_email(Message_ID="<a@x>"))

    assert read_one(folder).part_types == ("text/plain",)
