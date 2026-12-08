"""Acceptance tests: signature images are not attachments.

Each test names the rule of the step's contract it checks (rule5, rule6) in its name.

Rule 5: an `image/*` part with a `Content-ID` that an HTML part of the email references
(`cid:<address>`, `%XX` decoded, case-sensitive), and without `Content-Disposition:
attachment`, is not an attachment even with a file name: it is not in `attachments` and does
not block noise. The body, `part_types` and every other field stay as they are.

Rule 6: an image with `Content-Disposition: attachment`, or without a reference from the HTML,
is an attachment when it is one under the existing rules.

Emails are raw `.eml` bytes shaped like Outlook and Gmail signatures, parsed by `parse_eml` and
`FolderSource` from a temporary folder. The noise check runs through `noise_reason` and, on
PostgreSQL, through `run_filter` against the real API with the filter's key.
"""

import base64
from collections.abc import Callable
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from factories import ListSource
from mca_intake.adapters.base import InboundItem
from mca_intake.adapters.folder import FolderSource, parse_eml
from mca_intake.adapters.intake_api import IntakeApiClient
from mca_intake.core.filter import noise_reason, run_filter
from mca_intake.db.models import InboundItemRecord
from mca_intake.domain import Role

LOGO = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR signature logo bytes"
JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF banner bytes"
PDF = b"%PDF-1.7\n1 0 obj << /Type /Catalog >> endobj\n%%EOF\n"
CID = "image001.png@01DA1234.ABCD5678"
GMAIL_CID = "ii_lq8x3k2a0"

PLAIN = "Hi team,\r\nPlease see the update below.\r\n\r\nMike Castillo\r\nSummit Bridge Funding\r\n"
HTML_BODY = (
    "<html><head><style>p {{margin:0}}</style></head><body>"
    "<p>Hi team,</p><p>Please see the update below.</p>"
    '<p>Mike Castillo<br>Summit Bridge Funding<br><img src="{src}" alt="logo"></p>'
    "</body></html>"
)

AUTO_REPLY_HEADERS = (
    "Auto-Submitted: auto-replied\r\nPrecedence: bulk\r\nX-Autoreply: yes\r\n"
    "Subject: Automatic reply: Out of office until Dec 4\r\n"
)
NORMAL_HEADERS = "Subject: Re: Funding application - Summit Bridge\r\n"


# --- building emails ------------------------------------------------------------------------


def b64(data: bytes) -> str:
    return base64.encodebytes(data).decode("ascii").replace("\n", "\r\n")


def html(src: str = f"cid:{CID}") -> str:
    return HTML_BODY.format(src=src)


def image_part(
    *,
    content_type: str = "image/png",
    name: str | None = "image001.png",
    content_id: str | None = f"<{CID}>",
    disposition: str | None = 'inline; filename="image001.png"',
    data: bytes = LOGO,
) -> str:
    type_line = f"Content-Type: {content_type}"
    if name is not None:
        type_line += f'; name="{name}"'
    lines = [type_line, "Content-Transfer-Encoding: base64"]
    if content_id is not None:
        lines.append(f"Content-ID: {content_id}")
    if disposition is not None:
        lines.append(f"Content-Disposition: {disposition}")
    return "\r\n".join(lines) + "\r\n\r\n" + b64(data)


def text_part(content_type: str, text: str, disposition: str | None = None) -> str:
    lines = [f'Content-Type: {content_type}; charset="utf-8"', "Content-Transfer-Encoding: 8bit"]
    if disposition is not None:
        lines.append(f"Content-Disposition: {disposition}")
    return "\r\n".join(lines) + "\r\n\r\n" + text + "\r\n"


def pdf_part() -> str:
    return (
        'Content-Type: application/pdf; name="bank_statement_nov.pdf"\r\n'
        "Content-Transfer-Encoding: base64\r\n"
        'Content-Disposition: attachment; filename="bank_statement_nov.pdf"\r\n\r\n' + b64(PDF)
    )


def multipart(subtype: str, boundary: str, *parts: str, params: str = "") -> str:
    head = f'Content-Type: multipart/{subtype}; boundary="{boundary}"{params}\r\n\r\n'
    body = "".join(f"--{boundary}\r\n{part}\r\n" for part in parts)
    return head + body + f"--{boundary}--\r\n"


def envelope(body: str, *, headers: str = NORMAL_HEADERS, message_id: str = "sig-1") -> bytes:
    top = (
        "From: Mike Castillo <mike@summitbridgefunding.example>\r\n"
        "To: submissions@harborlinecapital.example\r\n"
        "Date: Wed, 02 Dec 2026 09:05:44 -0500\r\n"
        f"Message-ID: <{message_id}@summitbridgefunding.example>\r\n"
        "MIME-Version: 1.0\r\n"
    )
    return (top + headers + body).encode("utf-8")


def outlook_email(*images: str, html_text: str | None = None, **kwargs: str) -> bytes:
    """Outlook: related( alternative(plain, html), image... ), the HTML as the root."""
    alternative = multipart(
        "alternative",
        "_000_alt_",
        text_part("text/plain", PLAIN),
        text_part("text/html", html_text if html_text is not None else html()),
    )
    related = multipart(
        "related", "_004_rel_", alternative, *images, params='; type="multipart/alternative"'
    )
    return envelope(related, **kwargs)


def outlook_logo() -> str:
    return image_part()


def gmail_email(*images: str, html_text: str | None = None, **kwargs: str) -> bytes:
    """Gmail: related( html, image... ), no plain part, the image named only in Content-Type."""
    related = multipart(
        "related",
        "000000000000related",
        text_part("text/html", html_text if html_text is not None else html(f"cid:{GMAIL_CID}")),
        *images,
    )
    return envelope(related, **kwargs)


def gmail_logo() -> str:
    return (
        'Content-Type: image/png; name="logo.png"\r\n'
        "Content-Transfer-Encoding: base64\r\n"
        f"Content-ID: <{GMAIL_CID}>\r\n"
        f"X-Attachment-Id: {GMAIL_CID}\r\n\r\n" + b64(LOGO)
    )


def parse(tmp_path: Path, raw: bytes, name: str = "m.eml") -> InboundItem:
    path = tmp_path / name
    path.write_bytes(raw)
    return parse_eml(path, source="folder")


def files(item: InboundItem) -> list[tuple[str, str, bytes]]:
    return [(a.filename, a.content_type, a.content) for a in item.attachments]


# --- rule 5: a referenced signature image is not an attachment -----------------------------


def test_rule5_outlook_signature_logo_with_inline_filename_is_not_an_attachment(
    tmp_path: Path,
) -> None:
    item = parse(tmp_path, outlook_email(outlook_logo()))

    assert item.attachments == ()


def test_rule5_gmail_signature_logo_named_only_in_content_type_is_not_an_attachment(
    tmp_path: Path,
) -> None:
    item = parse(tmp_path, gmail_email(gmail_logo()))

    assert item.attachments == ()


@pytest.mark.parametrize(
    "disposition",
    [
        'inline; filename="image001.png"',
        "inline",
        None,
    ],
)
def test_rule5_referenced_logo_without_attachment_disposition_is_not_an_attachment(
    tmp_path: Path, disposition: str | None
) -> None:
    item = parse(tmp_path, outlook_email(image_part(disposition=disposition)))

    assert item.attachments == ()


@pytest.mark.parametrize(
    ("content_type", "name"),
    [("image/jpeg", "image002.jpg"), ("image/gif", "image003.gif")],
)
def test_rule5_any_image_type_referenced_by_the_html_is_not_an_attachment(
    tmp_path: Path, content_type: str, name: str
) -> None:
    image = image_part(
        content_type=content_type, name=name, disposition=f'inline; filename="{name}"'
    )

    item = parse(tmp_path, outlook_email(image))

    assert item.attachments == ()


def test_rule5_two_referenced_signature_images_are_both_left_out(tmp_path: Path) -> None:
    second_cid = "image002.jpg@01DA1234.ABCD5678"
    banner = image_part(
        content_type="image/jpeg",
        name="image002.jpg",
        content_id=f"<{second_cid}>",
        disposition='inline; filename="image002.jpg"',
        data=JPEG,
    )
    page = html().replace("</p></body>", f'<img src="cid:{second_cid}"></p></body>')

    item = parse(tmp_path, outlook_email(outlook_logo(), banner, html_text=page))

    assert item.attachments == ()


@pytest.mark.parametrize(
    "src",
    [
        "cid:image001%2Epng@01DA1234.ABCD5678",
        "cid:image001.png%4001DA1234.ABCD5678",
        "cid:%69%6D%61%67%65001.png@01DA1234.ABCD5678",
        "cid:image001%2epng%4001DA1234%2EABCD5678",
    ],
)
def test_rule5_a_percent_encoded_cid_reference_finds_the_image(tmp_path: Path, src: str) -> None:
    item = parse(tmp_path, outlook_email(outlook_logo(), html_text=html(src)))

    assert item.attachments == ()


def test_rule5_content_id_whitespace_around_the_brackets_does_not_matter(tmp_path: Path) -> None:
    item = parse(tmp_path, outlook_email(image_part(content_id=f"  <{CID}>  ")))

    assert item.attachments == ()


def test_rule5_referenced_image_outside_multipart_related_is_not_an_attachment(
    tmp_path: Path,
) -> None:
    alternative = multipart(
        "alternative",
        "_alt_",
        text_part("text/plain", PLAIN),
        text_part("text/html", html()),
    )
    mixed = multipart("mixed", "_mixed_", alternative, outlook_logo())

    item = parse(tmp_path, envelope(mixed))

    assert item.attachments == ()


def test_rule5_pdf_next_to_signature_logo_is_the_only_attachment(tmp_path: Path) -> None:
    related = multipart(
        "related",
        "_rel_",
        multipart(
            "alternative",
            "_alt_",
            text_part("text/plain", PLAIN),
            text_part("text/html", html()),
        ),
        outlook_logo(),
        params='; type="multipart/alternative"',
    )
    mixed = multipart("mixed", "_mixed_", related, pdf_part())

    item = parse(tmp_path, envelope(mixed))

    assert files(item) == [("bank_statement_nov.pdf", "application/pdf", PDF)]


def test_rule5_folder_source_leaves_the_signature_logo_out(tmp_path: Path) -> None:
    (tmp_path / "01.eml").write_bytes(outlook_email(outlook_logo()))

    items = list(FolderSource(tmp_path).fetch_new())

    assert len(items) == 1
    item = items[0]
    assert isinstance(item, InboundItem)
    assert item.attachments == ()


def test_rule5_body_and_part_types_do_not_change_outlook(tmp_path: Path) -> None:
    item = parse(tmp_path, outlook_email(outlook_logo()))

    assert item.body.strip() == PLAIN.replace("\r\n", "\n").strip()
    assert item.part_types == (
        "multipart/related",
        "multipart/alternative",
        "text/plain",
        "text/html",
        "image/png",
    )


def test_rule5_body_and_part_types_do_not_change_gmail_html_only(tmp_path: Path) -> None:
    item = parse(tmp_path, gmail_email(gmail_logo()))

    assert "Please see the update below." in item.body
    assert "Summit Bridge Funding" in item.body
    assert "<img" not in item.body
    assert "margin" not in item.body
    assert item.part_types == ("multipart/related", "text/html", "image/png")


def test_rule5_other_fields_match_the_same_email_with_an_attachment_logo(
    tmp_path: Path,
) -> None:
    inline = parse(tmp_path, outlook_email(outlook_logo()), "inline.eml")
    attached = parse(
        tmp_path,
        outlook_email(image_part(disposition='attachment; filename="image001.png"')),
        "attached.eml",
    )

    assert inline.attachments == ()
    assert len(attached.attachments) == 1
    for field in (
        "source",
        "external_id",
        "sender",
        "received_at",
        "body",
        "thread_key",
        "message_id",
        "in_reply_to",
        "references",
        "subject",
        "headers",
        "part_types",
    ):
        assert getattr(inline, field) == getattr(attached, field), field


def test_rule5_auto_reply_with_signature_logo_is_noise(tmp_path: Path) -> None:
    item = parse(tmp_path, outlook_email(outlook_logo(), headers=AUTO_REPLY_HEADERS))

    assert noise_reason(item, has_candidate=False) == (
        "Auto-Submitted: auto-replied; Precedence: bulk; X-Autoreply: yes"
    )
    assert noise_reason(item, has_candidate=True) is not None


def test_rule5_gmail_auto_reply_with_signature_logo_is_noise(tmp_path: Path) -> None:
    item = parse(tmp_path, gmail_email(gmail_logo(), headers=AUTO_REPLY_HEADERS))

    assert noise_reason(item, has_candidate=False) is not None


# --- rule 6: an image the HTML does not reference, or sent as attachment, is a file ---------


def test_rule6_referenced_image_with_attachment_disposition_is_an_attachment(
    tmp_path: Path,
) -> None:
    image = image_part(disposition='attachment; filename="image001.png"')

    item = parse(tmp_path, outlook_email(image))

    assert files(item) == [("image001.png", "image/png", LOGO)]


def test_rule6_image_with_content_id_but_no_reference_is_an_attachment(tmp_path: Path) -> None:
    page = html("https://summitbridgefunding.example/logo.png")

    item = parse(tmp_path, outlook_email(outlook_logo(), html_text=page))

    assert files(item) == [("image001.png", "image/png", LOGO)]


def test_rule6_reference_to_another_cid_does_not_cover_the_image(tmp_path: Path) -> None:
    page = html("cid:image009.png@01DA1234.ABCD5678")

    item = parse(tmp_path, outlook_email(outlook_logo(), html_text=page))

    assert files(item) == [("image001.png", "image/png", LOGO)]


def test_rule6_cid_match_is_case_sensitive(tmp_path: Path) -> None:
    page = html("cid:IMAGE001.PNG@01da1234.abcd5678")

    item = parse(tmp_path, outlook_email(outlook_logo(), html_text=page))

    assert files(item) == [("image001.png", "image/png", LOGO)]


def test_rule6_reference_only_in_the_plain_text_part_is_not_a_reference(tmp_path: Path) -> None:
    plain_ref = f"Logo: cid:{CID}\r\n"
    alternative = multipart("alternative", "_alt_", text_part("text/plain", plain_ref))
    related = multipart("related", "_rel_", alternative, outlook_logo())

    item = parse(tmp_path, envelope(related))

    assert files(item) == [("image001.png", "image/png", LOGO)]


def test_rule6_reference_from_an_attached_html_file_is_not_a_reference(tmp_path: Path) -> None:
    attached_page = text_part("text/html", html(), 'attachment; filename="page.html"')
    mixed = multipart(
        "mixed", "_mixed_", text_part("text/plain", PLAIN), attached_page, outlook_logo()
    )

    item = parse(tmp_path, envelope(mixed))

    assert [(name, kind) for name, kind, _ in files(item)] == [
        ("page.html", "text/html"),
        ("image001.png", "image/png"),
    ]


def test_rule6_image_without_content_id_is_an_attachment(tmp_path: Path) -> None:
    item = parse(tmp_path, outlook_email(image_part(content_id=None)))

    assert files(item) == [("image001.png", "image/png", LOGO)]


def test_rule6_referenced_non_image_part_is_an_attachment(tmp_path: Path) -> None:
    referenced_pdf = (
        'Content-Type: application/pdf; name="image001.png"\r\n'
        "Content-Transfer-Encoding: base64\r\n"
        f"Content-ID: <{CID}>\r\n"
        'Content-Disposition: inline; filename="image001.png"\r\n\r\n' + b64(PDF)
    )

    item = parse(tmp_path, outlook_email(referenced_pdf))

    assert files(item) == [("image001.png", "application/pdf", PDF)]


def test_rule6_unreferenced_inline_image_without_a_name_stays_no_attachment(
    tmp_path: Path,
) -> None:
    image = image_part(name=None, disposition="inline")

    item = parse(tmp_path, outlook_email(image, html_text=html("https://x.example/logo.png")))

    assert item.attachments == ()


def test_rule6_pdf_next_to_signature_logo_stays_an_attachment(tmp_path: Path) -> None:
    related = multipart(
        "related",
        "_rel_",
        text_part("text/html", html()),
        outlook_logo(),
    )
    mixed = multipart("mixed", "_mixed_", related, pdf_part())

    item = parse(tmp_path, envelope(mixed))

    assert ("bank_statement_nov.pdf", "application/pdf", PDF) in files(item)


def test_rule6_auto_reply_with_an_unreferenced_image_is_not_noise(tmp_path: Path) -> None:
    page = html("https://summitbridgefunding.example/logo.png")
    raw = outlook_email(outlook_logo(), html_text=page, headers=AUTO_REPLY_HEADERS)

    item = parse(tmp_path, raw)

    assert len(item.attachments) == 1
    assert noise_reason(item, has_candidate=False) is None


def test_rule6_body_and_part_types_with_an_attached_logo_are_as_before(tmp_path: Path) -> None:
    image = image_part(disposition='attachment; filename="image001.png"')

    item = parse(tmp_path, outlook_email(image))

    assert item.body.strip() == PLAIN.replace("\r\n", "\n").strip()
    assert item.part_types == (
        "multipart/related",
        "multipart/alternative",
        "text/plain",
        "text/html",
        "image/png",
    )


# --- end to end through the code filter, on PostgreSQL -------------------------------------


@pytest.fixture
def api(client_as: Callable[[Role], TestClient]) -> IntakeApiClient:
    return IntakeApiClient(client_as(Role.FILTER))


def stored(session: Session, external_id: str) -> InboundItemRecord:
    return session.scalars(
        select(InboundItemRecord).where(InboundItemRecord.external_id == external_id)
    ).one()


@pytest.mark.db
def test_rule5_filter_records_auto_reply_with_signature_logo_as_noise(
    tmp_path: Path, api: IntakeApiClient, session: Session
) -> None:
    (tmp_path / "01.eml").write_bytes(
        outlook_email(outlook_logo(), headers=AUTO_REPLY_HEADERS, message_id="ooo-logo")
    )

    results = run_filter(FolderSource(tmp_path), api)

    assert [(r.outcome, r.reason) for r in results] == [
        ("noise", "Auto-Submitted: auto-replied; Precedence: bulk; X-Autoreply: yes"),
    ]
    record = stored(session, "<ooo-logo@summitbridgefunding.example>")
    assert record.decision == "noise"


@pytest.mark.db
def test_rule6_filter_sends_auto_reply_with_attached_image_to_the_agent(
    tmp_path: Path, api: IntakeApiClient, session: Session
) -> None:
    raw = outlook_email(
        image_part(disposition='attachment; filename="image001.png"'),
        headers=AUTO_REPLY_HEADERS,
        message_id="ooo-file",
    )

    results = run_filter(ListSource(parse(tmp_path, raw)), api)

    assert [r.outcome for r in results] == ["agent"]
    assert stored(session, "<ooo-file@summitbridgefunding.example>").decision is None
