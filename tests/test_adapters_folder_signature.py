"""FolderSource: images the HTML shows by Content-ID (signature logos) are not attachments."""

import time
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from pathlib import Path

import pytest

from mca_intake.adapters import InboundItem
from mca_intake.adapters.folder import _cid_resources, _is_shown_image, parse_eml

PNG = b"\x89PNG\r\n\x1a\nlogo"
PDF = b"%PDF-1.7 synthetic statement"
BOUNDARY = "b1"
INNER = "b2"


def inline_image(
    *,
    content_id: str | None = "<image001.png@01DB0000.ABCD>",
    disposition: str = 'inline; filename="image001.png"',
    content_type: str = 'image/png; name="image001.png"',
) -> str:
    lines = [f"Content-Type: {content_type}", "Content-Transfer-Encoding: base64"]
    if content_id is not None:
        lines.append(f"Content-ID: {content_id}")
    if disposition:
        lines.append(f"Content-Disposition: {disposition}")
    return "\r\n".join([*lines, "", "iVBORw0KGgpsb2dv", ""])


def html_part(html: str, *, extra: str = "") -> str:
    headers = ["Content-Type: text/html; charset=utf-8"]
    if extra:
        headers.append(extra)
    return "\r\n".join([*headers, "", html, ""])


def pdf_attachment() -> str:
    return "\r\n".join(
        [
            "Content-Type: application/pdf",
            'Content-Disposition: attachment; filename="statement.pdf"',
            "Content-Transfer-Encoding: base64",
            "",
            "JVBERi0xLjcgc3ludGhldGljIHN0YXRlbWVudA==",
            "",
        ]
    )


def multipart_body(subtype: str, boundary: str, parts: list[str]) -> str:
    body = "".join(f"--{boundary}\r\n{part}\r\n" for part in parts)
    return f"Content-Type: multipart/{subtype}; boundary={boundary}\r\n\r\n{body}--{boundary}--\r\n"


def email_bytes(root: str) -> bytes:
    headers = "\r\n".join(
        [
            "From: Mike Castillo <mike@summitbridgefunding.example>",
            "To: submissions@harborlinecapital.example",
            "Subject: Out of office",
            "Message-ID: <sig@x>",
            "Date: Tue, 01 Dec 2026 10:12:37 -0500",
            "MIME-Version: 1.0",
        ]
    )
    return f"{headers}\r\n{root}".encode()


def related(html: str, image: str, *, extra: str = "") -> str:
    return multipart_body("related", BOUNDARY, [html_part(html, extra=extra), image])


def read_root(tmp_path: Path, root: str) -> InboundItem:
    path = tmp_path / "a.eml"
    path.write_bytes(email_bytes(root))
    return parse_eml(path, source="folder")


def names(item: InboundItem) -> list[str]:
    return [attachment.filename for attachment in item.attachments]


LOGO_HTML = '<p>Away</p><img src="cid:image001.png@01DB0000.ABCD">'


def test_logo_referenced_from_html_is_not_attachment(tmp_path: Path) -> None:
    item = read_root(tmp_path, related(LOGO_HTML, inline_image()))

    assert item.attachments == ()
    assert "image/png" in item.part_types
    assert item.body == "Away"


def test_percent_encoded_reference_matches_content_id(tmp_path: Path) -> None:
    html = '<img src="cid:image%30%30%31.png%4001DB0000.ABCD">'

    assert read_root(tmp_path, related(html, inline_image())).attachments == ()


def test_reference_without_quotes_or_in_css_matches(tmp_path: Path) -> None:
    unquoted = "<img src=cid:image001.png@01DB0000.ABCD>"
    css = '<div style="background:url(cid:image001.png@01DB0000.ABCD)">x</div>'

    assert read_root(tmp_path, related(unquoted, inline_image())).attachments == ()
    assert read_root(tmp_path, related(css, inline_image())).attachments == ()


def test_character_reference_in_reference_is_decoded(tmp_path: Path) -> None:
    html = '<img src="cid:image001.png&#64;01DB0000.ABCD">'

    assert read_root(tmp_path, related(html, inline_image())).attachments == ()


def test_reference_in_style_element_and_background_matches(tmp_path: Path) -> None:
    style = "<style>td { background: url('cid:image001.png@01DB0000.ABCD') }</style><td>x</td>"
    background = '<table><td background="cid:image001.png@01DB0000.ABCD">x</td></table>'

    assert read_root(tmp_path, related(style, inline_image())).attachments == ()
    assert read_root(tmp_path, related(background, inline_image())).attachments == ()


def test_cid_text_outside_resource_locations_does_not_count(tmp_path: Path) -> None:
    prose = "<p>see cid:image001.png@01DB0000.ABCD</p>"
    comment = '<!-- <img src="cid:image001.png@01DB0000.ABCD"> --><p>x</p>'
    link = '<a href="cid:image001.png@01DB0000.ABCD">logo</a>'

    for html in (prose, comment, link):
        assert names(read_root(tmp_path, related(html, inline_image()))) == ["image001.png"]


def test_unparsable_html_keeps_image(tmp_path: Path) -> None:
    html = '<img src="cid:image001.png@01DB0000.ABCD"><p>&#' + "1" * 5000 + ";</p>"

    assert names(read_root(tmp_path, related(html, inline_image()))) == ["image001.png"]


def test_css_matcher_is_linear_on_long_whitespace() -> None:
    page = "<p style='background: url(" + " " * 50_000 + "x)'>x</p>"
    started = time.perf_counter()

    assert _cid_resources(page) == []
    assert time.perf_counter() - started < 1


def test_content_id_without_brackets_and_with_spaces_matches(tmp_path: Path) -> None:
    bare = inline_image(content_id="image001.png@01DB0000.ABCD")
    spaced = inline_image(content_id="  < image001.png@01DB0000.ABCD >  ")

    assert read_root(tmp_path, related(LOGO_HTML, bare)).attachments == ()
    assert read_root(tmp_path, related(LOGO_HTML, spaced)).attachments == ()


def test_attachment_disposition_keeps_referenced_image(tmp_path: Path) -> None:
    image = inline_image(disposition='attachment; filename="image001.png"')

    assert names(read_root(tmp_path, related(LOGO_HTML, image))) == ["image001.png"]


def test_unreferenced_content_id_keeps_image(tmp_path: Path) -> None:
    html = '<img src="cid:other@01DB0000.ABCD">'

    assert names(read_root(tmp_path, related(html, inline_image()))) == ["image001.png"]


def test_reference_is_case_sensitive(tmp_path: Path) -> None:
    html = '<img src="cid:IMAGE001.png@01DB0000.ABCD">'

    assert names(read_root(tmp_path, related(html, inline_image()))) == ["image001.png"]


def test_reference_must_be_whole_content_id(tmp_path: Path) -> None:
    html = '<img src="cid:image001.png@01DB0000.ABCDE"><img src="cid:image001.png">'

    assert names(read_root(tmp_path, related(html, inline_image()))) == ["image001.png"]


def test_image_without_content_id_keeps_its_file(tmp_path: Path) -> None:
    image = inline_image(content_id=None)

    assert names(read_root(tmp_path, related(LOGO_HTML, image))) == ["image001.png"]


def test_empty_content_id_is_not_referenced(tmp_path: Path) -> None:
    html = '<img src="cid:">'

    assert names(read_root(tmp_path, related(html, inline_image(content_id="<>")))) == [
        "image001.png"
    ]


def test_referenced_part_that_is_not_an_image_stays(tmp_path: Path) -> None:
    part = inline_image(content_type='application/octet-stream; name="image001.png"')

    assert names(read_root(tmp_path, related(LOGO_HTML, part))) == ["image001.png"]


def test_reference_in_plain_text_does_not_count(tmp_path: Path) -> None:
    text = "Content-Type: text/plain\r\n\r\nsee cid:image001.png@01DB0000.ABCD\r\n"
    root = multipart_body("mixed", BOUNDARY, [text, inline_image()])

    assert names(read_root(tmp_path, root)) == ["image001.png"]


def test_reference_in_attached_html_does_not_count(tmp_path: Path) -> None:
    attached = html_part(LOGO_HTML, extra='Content-Disposition: attachment; filename="page.html"')
    root = multipart_body("mixed", BOUNDARY, [attached, inline_image()])

    assert names(read_root(tmp_path, root)) == ["page.html", "image001.png"]


def test_pdf_beside_logo_stays_and_is_numbered_first(tmp_path: Path) -> None:
    nameless_pdf = pdf_attachment().replace('; filename="statement.pdf"', "")
    inner = related(LOGO_HTML, inline_image())
    root = multipart_body("mixed", INNER, [inner, nameless_pdf, pdf_attachment()])

    item = read_root(tmp_path, root)

    assert names(item) == ["attachment-1.pdf", "statement.pdf"]
    assert item.attachments[1].content == PDF


def test_html_from_alternative_part_references_logo(tmp_path: Path) -> None:
    text = "Content-Type: text/plain\r\n\r\nAway\r\n"
    alternative = multipart_body("alternative", INNER, [text, html_part(LOGO_HTML)])
    root = multipart_body("related", BOUNDARY, [alternative, inline_image()])

    item = read_root(tmp_path, root)

    assert item.attachments == ()
    assert item.body.strip() == "Away"


def test_unreadable_disposition_keeps_image(monkeypatch: pytest.MonkeyPatch) -> None:
    part = BytesParser(policy=policy.default).parsebytes(inline_image().encode())
    assert isinstance(part, EmailMessage)
    cids = frozenset({"image001.png@01DB0000.ABCD"})
    assert _is_shown_image(part, cids)

    def unreadable() -> str:
        raise ValueError("bad header")

    monkeypatch.setattr(part, "get_content_disposition", unreadable)

    assert not _is_shown_image(part, cids)


def test_undecodable_html_and_odd_content_id_do_not_crash(tmp_path: Path) -> None:
    html = "\r\n".join(
        [
            "Content-Type: text/html; charset=no-such-charset",
            "Content-Transfer-Encoding: base64",
            "",
            "!!not base64 at all \xff",
            "",
        ]
    )
    image = inline_image(content_id="<\x00weird id>")
    root = multipart_body("related", BOUNDARY, [html, image])

    assert names(read_root(tmp_path, root)) == ["image001.png"]
