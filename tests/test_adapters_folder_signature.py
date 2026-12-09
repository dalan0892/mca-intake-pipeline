"""FolderSource: images the HTML shows by Content-ID (signature logos) are not attachments."""

from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from pathlib import Path

import pytest

from mca_intake.adapters import InboundItem
from mca_intake.adapters.folder import _is_shown_image, parse_eml

PDF = b"%PDF-1.7 synthetic statement"
BOUNDARY = "b1"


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


def test_reference_without_quotes_or_in_css_matches(tmp_path: Path) -> None:
    unquoted = "<img src=cid:image001.png@01DB0000.ABCD>"
    css = '<div style="background:url(cid:image001.png@01DB0000.ABCD)">x</div>'

    assert read_root(tmp_path, related(unquoted, inline_image())).attachments == ()
    assert read_root(tmp_path, related(css, inline_image())).attachments == ()


def test_reference_in_style_element_and_background_matches(tmp_path: Path) -> None:
    style = "<style>td { background: url('cid:image001.png@01DB0000.ABCD') }</style><td>x</td>"
    background = '<table><td background="cid:image001.png@01DB0000.ABCD">x</td></table>'

    assert read_root(tmp_path, related(style, inline_image())).attachments == ()
    assert read_root(tmp_path, related(background, inline_image())).attachments == ()


def test_unparsable_html_keeps_image(tmp_path: Path) -> None:
    html = '<img src="cid:image001.png@01DB0000.ABCD"><p>&#' + "1" * 5000 + ";</p>"

    assert names(read_root(tmp_path, related(html, inline_image()))) == ["image001.png"]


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
