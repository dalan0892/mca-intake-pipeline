"""Acceptance tests: attached emails.

Each test names the rule of the step's contract it checks (r7, r8, r9) in its name.

Rule 7: a `message/rfc822` attachment is stored byte for byte as its body stands in the source
`.eml` (line endings, headers and their order unchanged); its sha256 is over those bytes.
Example: `filter/05` gives the sha256 of its `expected.json`.

Rule 8: a `message/rfc822`, `message/global`, `text/rfc822-headers` or `message/global-headers`
part inside a `multipart/report` (any `report-type`, also a report nested in another multipart)
is not an attachment. Example: `filter/09`, `filter/10` give 0 attachments.

Rule 9: unchanged: `message/rfc822` outside a report is an attachment (a forward); attached
emails are not opened; the limit on the number of attachments; signature images (`cid:`); the
body of the email.

The body of a part is the bytes between the blank line that ends its headers and the line break
before the next boundary line (RFC 2046: that line break belongs to the boundary). Emails are
built as raw bytes in the tests and read by `parse_eml` and `FolderSource` from a temporary
folder.
"""

import base64
import hashlib
import json
from pathlib import Path

import pytest
from covertable import make

from mca_intake.adapters.base import InboundItem
from mca_intake.adapters.folder import FolderSource, parse_eml

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures" / "filter"
CRLF = b"\r\n"
LF = b"\n"
PDF = b"%PDF-1.7\n1 0 obj << /Type /Catalog >> endobj\n%%EOF\n"
OUTER_TEXT = "Hi Priya, the merchant's application is attached as an email. Thanks, Dana"
INNER_TEXT = "Original application from the merchant, see the PDFs"
NOTICE_TEXT = "Delivery to the following recipient failed permanently: ops@nowhere.example"
RETURNED_TYPES = (
    "message/rfc822",
    "message/global",
    "text/rfc822-headers",
    "message/global-headers",
)


# --- building emails ------------------------------------------------------------------------


def lines(eol: bytes, *items: str | bytes) -> bytes:
    """Lines joined and ended by `eol`."""
    return b"".join(
        (item.encode("utf-8") if isinstance(item, str) else item) + eol for item in items
    )


def part(eol: bytes, headers: list[str], body: bytes) -> bytes:
    """A MIME part: its headers, a blank line, its body exactly as given."""
    return lines(eol, *headers) + eol + body


def multipart(eol: bytes, content_type: str, boundary: str, *parts: bytes) -> bytes:
    """A multipart entity; each part body is followed by `eol` and the next boundary line."""
    head = lines(eol, f'Content-Type: {content_type}; boundary="{boundary}"') + eol
    delimited = b"".join(f"--{boundary}".encode() + eol + p + eol for p in parts)
    return head + delimited + f"--{boundary}--".encode() + eol


def envelope(eol: bytes, entity: bytes, *, message_id: str = "outer-1") -> bytes:
    """Top-level headers of an email from a broker, then the entity (its own headers first)."""
    top = lines(
        eol,
        "From: Dana Ortiz <dana@summitbridgefunding.example>",
        "To: submissions@harborlinecapital.example",
        "Subject: Fwd: Canarsie Laundromat Corp - application",
        "Date: Mon, 07 Dec 2026 10:15:00 -0500",
        f"Message-ID: <{message_id}@summitbridgefunding.example>",
        "MIME-Version: 1.0",
    )
    return top + entity


def b64(eol: bytes, data: bytes) -> bytes:
    return base64.encodebytes(data).replace(b"\n", eol)


def text_part(eol: bytes, text: str, content_type: str = "text/plain") -> bytes:
    headers = [f"Content-Type: {content_type}; charset=utf-8", "Content-Transfer-Encoding: 8bit"]
    return part(eol, headers, text.encode("utf-8"))


def pdf_part(eol: bytes, name: str = "bank_statement_nov.pdf") -> bytes:
    headers = [
        f'Content-Type: application/pdf; name="{name}"',
        "Content-Transfer-Encoding: base64",
        f'Content-Disposition: attachment; filename="{name}"',
    ]
    return part(eol, headers, b64(eol, PDF).rstrip(eol))


def odd_inner_email(eol: bytes) -> bytes:
    """An email whose headers a re-serialization would change: casing, order, folding, spacing.

    It carries 8bit UTF-8, a line longer than 78 characters, trailing spaces, a preamble and an
    epilogue, and two PDFs of its own.
    """
    long_line = "Note: " + "the merchant asked us to keep this very long line unfolded " * 3
    inner = multipart(
        eol,
        "multipart/mixed",
        "inner-boundary",
        text_part(eol, f"{INNER_TEXT} Caf\u00e9 \u2713 \u2014 done  "),
        pdf_part(eol, "CanarsieLaundromat_App.pdf"),
        pdf_part(eol, "CanarsieLaundromat_Statements.pdf"),
    )
    # The inner multipart head is rewritten by hand: lowercase name, extra spaces, folded params.
    inner = inner.replace(
        b'Content-Type: multipart/mixed; boundary="inner-boundary"',
        b"content-TYPE:   multipart/MIXED;" + eol + b'\t boundary="inner-boundary"',
        1,
    )
    head = lines(
        eol,
        "received: from mail-sor-f41.google.example ([209.85.220.41])",
        "\tby mx.northlakecapital.example with SMTPS id x7so;  Sun, 06 Dec 2026 16:20:03 -0500",
        "SUBJECT:   Canarsie   Laundromat  Corp  -  application   ",
        'from: "Baptiste,  Andre"   <andre@canarsiewash.example>',
        "X-NoSpace:value-without-a-space",
        "X-Folded: first",
        "  second",
        "\tthird",
        f"X-Long: {long_line}",
        "to: priya@northlakecapital.example",
        "Date: Sun, 6 Dec 2026 16:20:02 -0500",
        "message-id: <CA3lKLUU5j7S4InuCDdmgbc@mail.gmail.example>",
        "MIME-Version: 1.0",
    )
    body = inner.replace(
        eol + b"--inner-boundary" + eol,
        eol + b"preamble line  " + eol + b"--inner-boundary" + eol,
        1,
    )
    return head + body + b"epilogue with trailing spaces   " + eol


def forward_part(
    eol: bytes,
    inner: bytes,
    *,
    type_line: str = "Content-Type: message/rfc822",
    disposition: str | None = 'attachment; filename="Canarsie Laundromat Corp - application.eml"',
) -> bytes:
    headers = [type_line, "Content-Transfer-Encoding: 8bit"]
    if disposition is not None:
        headers.append(f"Content-Disposition: {disposition}")
    return part(eol, headers, inner)


def forward_email(eol: bytes, *forwards: bytes) -> bytes:
    return envelope(
        eol,
        multipart(eol, "multipart/mixed", "outer-boundary", text_part(eol, OUTER_TEXT), *forwards),
    )


def returned_email(eol: bytes, content_type: str = "message/rfc822") -> bytes:
    """The returned email (or its headers) as a report part carries it."""
    head = lines(
        eol,
        "From: Harborline Capital <submissions@harborlinecapital.example>",
        "To: ops@nowhere.example",
        "Subject: Missing documents for your application",
        "Date: Mon, 07 Dec 2026 09:00:00 -0500",
        "Message-ID: <outbox-17@harborlinecapital.example>",
    )
    if content_type in {"text/rfc822-headers", "message/global-headers"}:
        return head
    return head + eol + b"Please send the last three bank statements." + eol


def returned_part(
    eol: bytes,
    content_type: str,
    *,
    disposition: str | None = None,
    name: str | None = None,
    inner: bytes | None = None,
) -> bytes:
    type_line = f"Content-Type: {content_type}"
    if name is not None:
        type_line += f'; name="{name}"'
    headers = [type_line]
    if disposition is not None:
        headers.append(f"Content-Disposition: {disposition}")
    return part(eol, headers, inner if inner is not None else returned_email(eol, content_type))


def status_part(eol: bytes, content_type: str = "message/delivery-status") -> bytes:
    body = lines(
        eol,
        "Reporting-MTA: dns; relay.harborlinecapital.example",
        "",
        "Final-Recipient: rfc822; ops@nowhere.example",
        "Action: failed",
        "Status: 5.1.1",
    )
    return part(eol, [f"Content-Type: {content_type}"], body.rstrip(eol))


def report(
    eol: bytes,
    returned: bytes,
    *,
    report_type: str | None = "delivery-status",
    status_type: str = "message/delivery-status",
    extra: tuple[bytes, ...] = (),
) -> bytes:
    content_type = "multipart/report"
    if report_type is not None:
        content_type += f"; report-type={report_type}"
    return multipart(
        eol,
        content_type,
        "report-boundary",
        text_part(eol, NOTICE_TEXT),
        status_part(eol, status_type),
        returned,
        *extra,
    )


def bounce_email(eol: bytes, entity: bytes) -> bytes:
    top = lines(
        eol,
        "From: Mail Delivery System <postmaster@relay.harborlinecapital.example>",
        "To: submissions@harborlinecapital.example",
        "Subject: Undelivered Mail Returned to Sender",
        "Date: Mon, 07 Dec 2026 09:01:00 -0500",
        "Message-ID: <bounce-1@relay.harborlinecapital.example>",
        "MIME-Version: 1.0",
    )
    return top + entity


def parse(tmp_path: Path, raw: bytes, name: str = "email.eml") -> InboundItem:
    path = tmp_path / name
    path.write_bytes(raw)
    return parse_eml(path, source="folder")


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def expected_attachment_rows(case: str) -> list[tuple[int, str, str, str]]:
    expected = json.loads((FIXTURES / case / "expected.json").read_text(encoding="utf-8"))
    rows = expected["db"]["inbound_attachments"]["added"]
    return [(r["position"], r["filename"], r["content_type"], r["sha256"]) for r in rows]


def fixture_item(case: str) -> InboundItem:
    (path,) = sorted((FIXTURES / case).glob("*.eml"))
    return parse_eml(path, source="folder")


def rows(item: InboundItem) -> list[tuple[int, str, str, str]]:
    return [
        (position, a.filename, a.content_type, a.sha256)
        for position, a in enumerate(item.attachments)
    ]


# --- rule 7: the bytes of an attached email are the bytes of the file ----------------------


@pytest.mark.parametrize("eol", [CRLF, LF], ids=["crlf", "lf"])
def test_r7_attached_email_content_is_the_exact_body_bytes_of_its_part(
    tmp_path: Path, eol: bytes
) -> None:
    inner = odd_inner_email(eol)
    raw = forward_email(eol, forward_part(eol, inner))
    assert raw.count(inner) == 1

    (attachment,) = parse(tmp_path, raw).attachments

    assert attachment.content_type == "message/rfc822"
    assert attachment.content == inner
    assert attachment.sha256 == sha(inner)
    assert attachment.size == len(inner)


def test_r7_attached_email_keeps_lf_line_endings_and_gains_no_cr(tmp_path: Path) -> None:
    inner = odd_inner_email(LF)

    (attachment,) = parse(tmp_path, forward_email(LF, forward_part(LF, inner))).attachments

    assert b"\r" not in attachment.content
    assert attachment.content == inner


def test_r7_attached_email_keeps_crlf_line_endings(tmp_path: Path) -> None:
    inner = odd_inner_email(CRLF)

    (attachment,) = parse(tmp_path, forward_email(CRLF, forward_part(CRLF, inner))).attachments

    assert attachment.content.count(b"\r\n") == inner.count(b"\r\n")
    assert attachment.content == inner


def test_r7_attached_email_headers_keep_their_order_casing_and_folding(tmp_path: Path) -> None:
    inner = odd_inner_email(CRLF)

    (attachment,) = parse(tmp_path, forward_email(CRLF, forward_part(CRLF, inner))).attachments

    head = attachment.content.split(b"\r\n\r\n", 1)[0]
    assert head == inner.split(b"\r\n\r\n", 1)[0]
    assert head.startswith(b"received: from mail-sor-f41.google.example ([209.85.220.41])\r\n\tby")
    assert b"X-Folded: first\r\n  second\r\n\tthird\r\n" in head
    assert b"SUBJECT:   Canarsie   Laundromat  Corp  -  application   \r\n" in head
    assert b"X-NoSpace:value-without-a-space\r\n" in head


def test_r7_attached_email_without_a_final_line_break_ends_where_its_body_ends(
    tmp_path: Path,
) -> None:
    inner = b"From: andre@canarsiewash.example\r\nSubject: app\r\n\r\nshort body, no line break"

    (attachment,) = parse(tmp_path, forward_email(CRLF, forward_part(CRLF, inner))).attachments

    assert attachment.content == inner
    assert attachment.sha256 == sha(inner)


def test_r7_attached_email_with_casing_of_its_part_headers_is_kept_exactly(
    tmp_path: Path,
) -> None:
    inner = odd_inner_email(CRLF)
    forward = forward_part(
        CRLF,
        inner,
        type_line='content-type:  Message/RFC822;\r\n\tname="app.eml"',
        disposition='ATTACHMENT;\r\n filename="app.eml"',
    )

    (attachment,) = parse(tmp_path, forward_email(CRLF, forward)).attachments

    assert attachment.content == inner


def test_r7_each_of_several_attached_emails_keeps_its_own_bytes(tmp_path: Path) -> None:
    first = odd_inner_email(CRLF)
    second = b"From: b@example.example\r\nSubject:  second  \r\n\r\nsecond body\r\n\r\n"
    raw = forward_email(
        CRLF,
        forward_part(CRLF, first),
        forward_part(CRLF, second, disposition='attachment; filename="second.eml"'),
    )

    attachments = parse(tmp_path, raw).attachments

    assert [a.content for a in attachments] == [first, second]
    assert [a.sha256 for a in attachments] == [sha(first), sha(second)]


def test_r7_folder_source_gives_the_same_bytes(tmp_path: Path) -> None:
    inner = odd_inner_email(LF)
    (tmp_path / "forward.eml").write_bytes(forward_email(LF, forward_part(LF, inner)))

    (item,) = FolderSource(tmp_path).fetch_new()

    assert isinstance(item, InboundItem)
    assert [a.content for a in item.attachments] == [inner]


def test_r7_fixture_filter_05_gives_the_sha256_of_its_expected_json() -> None:
    item = fixture_item("05")

    assert rows(item) == expected_attachment_rows("05")
    (attachment,) = item.attachments
    raw = next((FIXTURES / "05").glob("*.eml")).read_bytes()
    assert raw.count(attachment.content) == 1


# --- rule 8: a returned email inside a report is not an attachment --------------------------


REPORT_KINDS: dict[str, tuple[str | None, str]] = {
    "delivery-status": ("delivery-status", "message/delivery-status"),
    "disposition-notification": ("disposition-notification", "message/disposition-notification"),
    "no-report-type": (None, "message/delivery-status"),
    "other-report-type": ("feedback-report", "message/feedback-report"),
}
DISPOSITIONS: dict[str, tuple[str | None, str | None]] = {
    "bare": (None, None),
    "disposition-attachment": ("attachment", None),
    "disposition-with-filename": ('attachment; filename="returned.eml"', None),
    "name-only": (None, "returned.eml"),
    "inline-with-filename": ('inline; filename="returned.eml"', None),
}


def report_email(
    eol: bytes, content_type: str, kind: str, disposition: str, *, nested: bool = False
) -> bytes:
    disposition_value, name = DISPOSITIONS[disposition]
    returned = returned_part(eol, content_type, disposition=disposition_value, name=name)
    report_type, status_type = REPORT_KINDS[kind]
    entity = report(eol, returned, report_type=report_type, status_type=status_type)
    if nested:
        entity = multipart(eol, "multipart/mixed", "wrapper-boundary", entity)
    return bounce_email(eol, entity)


@pytest.mark.parametrize(
    ("content_type", "kind", "disposition"),
    make([list(RETURNED_TYPES), list(REPORT_KINDS), list(DISPOSITIONS)]),
)
def test_r8_returned_part_inside_a_report_is_not_an_attachment(
    tmp_path: Path, content_type: str, kind: str, disposition: str
) -> None:
    item = parse(tmp_path, report_email(CRLF, content_type, kind, disposition))

    assert item.attachments == ()


@pytest.mark.parametrize(
    ("content_type", "disposition"),
    [
        ("message/rfc822", "disposition-with-filename"),
        ("message/global", "bare"),
        ("text/rfc822-headers", "name-only"),
        ("message/global-headers", "inline-with-filename"),
    ],
)
def test_r8_returned_part_of_a_report_nested_in_multipart_mixed_is_not_an_attachment(
    tmp_path: Path, content_type: str, disposition: str
) -> None:
    raw = report_email(CRLF, content_type, "delivery-status", disposition, nested=True)

    assert parse(tmp_path, raw).attachments == ()


def test_r8_report_nested_two_levels_deep_has_no_returned_attachment(tmp_path: Path) -> None:
    returned = returned_part(CRLF, "message/rfc822", disposition='attachment; filename="r.eml"')
    entity = multipart(
        CRLF,
        "multipart/mixed",
        "outer-wrapper",
        multipart(CRLF, "multipart/alternative", "middle-wrapper", report(CRLF, returned)),
    )

    assert parse(tmp_path, bounce_email(CRLF, entity)).attachments == ()


@pytest.mark.parametrize("eol", [CRLF, LF], ids=["crlf", "lf"])
def test_r8_types_are_compared_ignoring_case(tmp_path: Path, eol: bytes) -> None:
    returned = returned_part(
        eol, "MESSAGE/RFC822", disposition='Attachment; filename="returned.eml"'
    )
    entity = report(eol, returned, report_type="Delivery-Status")
    entity = entity.replace(b"multipart/report", b"Multipart/REPORT", 1)

    assert parse(tmp_path, bounce_email(eol, entity)).attachments == ()


def test_r8_folder_source_gives_no_attachment_for_a_returned_email(tmp_path: Path) -> None:
    raw = report_email(LF, "message/rfc822", "delivery-status", "disposition-with-filename")
    (tmp_path / "bounce.eml").write_bytes(raw)

    (item,) = FolderSource(tmp_path).fetch_new()

    assert isinstance(item, InboundItem)
    assert item.attachments == ()


@pytest.mark.parametrize("case", ["09", "10"])
def test_r8_fixture_bounces_have_no_attachments(case: str) -> None:
    assert fixture_item(case).attachments == ()
    assert expected_attachment_rows(case) == []


def test_r8_fixture_filter_18_gives_the_attachment_rows_of_its_expected_json() -> None:
    assert rows(fixture_item("18")) == expected_attachment_rows("18")


# --- rule 9: what does not change ------------------------------------------------------------


@pytest.mark.parametrize(
    "disposition",
    [None, "attachment", 'attachment; filename="app.eml"', "inline"],
    ids=["bare", "attachment", "attachment-with-filename", "inline"],
)
def test_r9_forwarded_email_outside_a_report_is_an_attachment(
    tmp_path: Path, disposition: str | None
) -> None:
    inner = odd_inner_email(CRLF)
    raw = forward_email(CRLF, forward_part(CRLF, inner, disposition=disposition))

    (attachment,) = parse(tmp_path, raw).attachments

    assert attachment.content_type == "message/rfc822"
    expected_name = "app.eml" if disposition and "filename" in disposition else "attachment-1.eml"
    assert attachment.filename == expected_name


def test_r9_forwarded_email_keeps_its_filename(tmp_path: Path) -> None:
    raw = forward_email(CRLF, forward_part(CRLF, odd_inner_email(CRLF)))

    (attachment,) = parse(tmp_path, raw).attachments

    assert attachment.filename == "Canarsie Laundromat Corp - application.eml"


def test_r9_forwarded_email_that_is_itself_a_bounce_is_one_attachment(tmp_path: Path) -> None:
    returned = returned_part(CRLF, "message/rfc822", disposition="attachment")
    bounce = bounce_email(CRLF, report(CRLF, returned, extra=(pdf_part(CRLF),)))
    raw = forward_email(CRLF, forward_part(CRLF, bounce))

    (attachment,) = parse(tmp_path, raw).attachments

    assert attachment.content_type == "message/rfc822"
    assert attachment.filename == "Canarsie Laundromat Corp - application.eml"


def test_r7_forwarded_bounce_keeps_its_exact_bytes(tmp_path: Path) -> None:
    returned = returned_part(LF, "message/rfc822", disposition="attachment")
    bounce = bounce_email(LF, report(LF, returned, extra=(pdf_part(LF),)))
    raw = forward_email(LF, forward_part(LF, bounce))

    (attachment,) = parse(tmp_path, raw).attachments

    assert attachment.content == bounce


def test_r9_pdfs_inside_an_attached_email_are_not_attachments(tmp_path: Path) -> None:
    raw = forward_email(CRLF, forward_part(CRLF, odd_inner_email(CRLF)), pdf_part(CRLF))

    attachments = parse(tmp_path, raw).attachments

    assert [(a.filename, a.content_type) for a in attachments] == [
        ("Canarsie Laundromat Corp - application.eml", "message/rfc822"),
        ("bank_statement_nov.pdf", "application/pdf"),
    ]


def test_r9_pdfs_inside_a_returned_email_are_not_attachments(tmp_path: Path) -> None:
    returned_inner = forward_email(CRLF, pdf_part(CRLF, "returned_statement.pdf"))
    returned = returned_part(CRLF, "message/rfc822", inner=returned_inner)

    attachments = parse(tmp_path, bounce_email(CRLF, report(CRLF, returned))).attachments

    assert [a for a in attachments if a.content_type == "application/pdf"] == []


def test_r8_returned_email_with_pdfs_inside_gives_no_attachment(tmp_path: Path) -> None:
    returned_inner = forward_email(CRLF, pdf_part(CRLF, "returned_statement.pdf"))
    returned = returned_part(CRLF, "message/rfc822", inner=returned_inner)

    assert parse(tmp_path, bounce_email(CRLF, report(CRLF, returned))).attachments == ()


def pdf_inside_report_email() -> bytes:
    returned = returned_part(CRLF, "message/rfc822", disposition="attachment")
    return bounce_email(CRLF, report(CRLF, returned, extra=(pdf_part(CRLF),)))


def pdf_next_to_nested_report_email() -> bytes:
    returned = returned_part(CRLF, "message/rfc822", disposition='attachment; filename="r.eml"')
    entity = multipart(
        CRLF, "multipart/mixed", "wrapper-boundary", report(CRLF, returned), pdf_part(CRLF)
    )
    return bounce_email(CRLF, entity)


PDF_ROW = ("bank_statement_nov.pdf", "application/pdf", PDF)


def test_r9_pdf_inside_a_report_next_to_the_returned_part_is_an_attachment(
    tmp_path: Path,
) -> None:
    attachments = parse(tmp_path, pdf_inside_report_email()).attachments

    assert PDF_ROW in [(a.filename, a.content_type, a.content) for a in attachments]


def test_r8_pdf_inside_a_report_is_the_only_attachment(tmp_path: Path) -> None:
    attachments = parse(tmp_path, pdf_inside_report_email()).attachments

    assert [(a.filename, a.content_type, a.content) for a in attachments] == [PDF_ROW]


def test_r9_pdf_next_to_a_nested_report_is_an_attachment(tmp_path: Path) -> None:
    attachments = parse(tmp_path, pdf_next_to_nested_report_email()).attachments

    assert PDF_ROW in [(a.filename, a.content_type, a.content) for a in attachments]


def test_r8_pdf_next_to_a_nested_report_is_the_only_attachment(tmp_path: Path) -> None:
    attachments = parse(tmp_path, pdf_next_to_nested_report_email()).attachments

    assert [(a.filename, a.content_type, a.content) for a in attachments] == [PDF_ROW]


def test_r9_body_of_a_forward_is_the_outer_text(tmp_path: Path) -> None:
    raw = forward_email(CRLF, forward_part(CRLF, odd_inner_email(CRLF)))

    assert parse(tmp_path, raw).body == OUTER_TEXT


@pytest.mark.parametrize("content_type", RETURNED_TYPES)
def test_r9_body_of_a_bounce_is_the_notice_not_the_returned_email(
    tmp_path: Path, content_type: str
) -> None:
    raw = report_email(CRLF, content_type, "delivery-status", "bare")

    assert parse(tmp_path, raw).body == NOTICE_TEXT


def test_r9_body_of_a_bounce_without_a_notice_does_not_come_from_the_returned_email(
    tmp_path: Path,
) -> None:
    returned = returned_part(CRLF, "message/rfc822")
    entity = multipart(
        CRLF,
        "multipart/report; report-type=delivery-status",
        "report-boundary",
        status_part(CRLF),
        returned,
    )

    body = parse(tmp_path, bounce_email(CRLF, entity)).body

    assert "Please send the last three bank statements" not in body


FIXTURE_BODY_SHA256 = {
    "05": "445ff96b90bace8b7808e536335381ff279e3a48da669a9cc178b9df5fd032bb",
    "09": "a3d54483a3432089329df4c01523fa2faf1c652ac94e8e52127c4906f64d221d",
    "10": "9c85f504b5984ed1d8c908b2a3b2d78bc88d6aa92e20c1c6bf41948827ca4221",
    "18": "241c619c2e6c72f1016cc25e3e51343b5ecddf14a0a8b1ac693a5cd2e6983322",
}
"""sha256 of the UTF-8 body each fixture gives before this step."""


@pytest.mark.parametrize("case", sorted(FIXTURE_BODY_SHA256))
def test_r9_body_of_the_fixtures_is_unchanged(case: str) -> None:
    body = fixture_item(case).body

    assert sha(body.encode("utf-8")) == FIXTURE_BODY_SHA256[case]


def test_r9_signature_image_shown_by_cid_is_still_not_an_attachment(tmp_path: Path) -> None:
    cid = "image001.png@01DA1234.ABCD5678"
    html = f'<html><body><p>{OUTER_TEXT}</p><img src="cid:{cid}"></body></html>'
    image = part(
        CRLF,
        [
            'Content-Type: image/png; name="image001.png"',
            "Content-Transfer-Encoding: base64",
            f"Content-ID: <{cid}>",
            'Content-Disposition: inline; filename="image001.png"',
        ],
        b64(CRLF, b"\x89PNG\r\n\x1a\nlogo").rstrip(CRLF),
    )
    related = multipart(
        CRLF, "multipart/related", "related-boundary", text_part(CRLF, html, "text/html"), image
    )
    inner = odd_inner_email(CRLF)
    raw = envelope(
        CRLF, multipart(CRLF, "multipart/mixed", "outer", related, forward_part(CRLF, inner))
    )

    attachments = parse(tmp_path, raw).attachments

    assert [a.content_type for a in attachments] == ["message/rfc822"]


def test_r9_signature_image_with_attachment_disposition_is_still_an_attachment(
    tmp_path: Path,
) -> None:
    cid = "logo@example"
    html = f'<html><body><p>{OUTER_TEXT}</p><img src="cid:{cid}"></body></html>'
    image = part(
        CRLF,
        [
            "Content-Type: image/png",
            "Content-Transfer-Encoding: base64",
            f"Content-ID: <{cid}>",
            'Content-Disposition: attachment; filename="logo.png"',
        ],
        b64(CRLF, b"\x89PNG\r\n\x1a\nlogo").rstrip(CRLF),
    )
    related = multipart(
        CRLF, "multipart/related", "related-boundary", text_part(CRLF, html, "text/html"), image
    )

    attachments = parse(tmp_path, envelope(CRLF, related)).attachments

    assert [a.filename for a in attachments] == ["logo.png"]


def test_r9_attachment_count_limit_still_applies_to_forwarded_emails(tmp_path: Path) -> None:
    forwards = [
        forward_part(
            CRLF,
            f"From: m{n}@example.example\r\nSubject: {n}\r\n\r\nbody {n}\r\n".encode(),
            disposition=f'attachment; filename="fwd-{n:03}.eml"',
        )
        for n in range(1, 202)
    ]

    attachments = parse(tmp_path, forward_email(CRLF, *forwards)).attachments

    assert len(attachments) == 200
    assert attachments[0].filename == "fwd-001.eml"
    assert attachments[-1].filename == "fwd-200.eml"


def test_r8_returned_parts_do_not_take_places_within_the_count_limit(tmp_path: Path) -> None:
    pdfs = tuple(pdf_part(CRLF, f"doc-{n:03}.pdf") for n in range(1, 202))
    returned = returned_part(CRLF, "message/rfc822", disposition='attachment; filename="r.eml"')
    entity = report(CRLF, returned, extra=pdfs)

    attachments = parse(tmp_path, bounce_email(CRLF, entity)).attachments

    assert len(attachments) == 200
    assert attachments[0].filename == "doc-001.pdf"
    assert attachments[-1].filename == "doc-200.pdf"
