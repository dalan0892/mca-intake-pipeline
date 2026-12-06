"""A folder of `.eml` files as a source, used by tests and evals.

Pure parsing: no database and no network. The folder is read without state, so every
`fetch_new()` returns every email in it; the API drops what it has seen before.
"""

import hashlib
import mimetypes
import re
from collections.abc import Iterator
from datetime import UTC, datetime
from email import policy
from email.message import EmailMessage, Message, MIMEPart
from email.parser import BytesParser
from html.parser import HTMLParser
from pathlib import Path

from mca_intake.adapters.base import Attachment, InboundItem
from mca_intake.errors import IntakeError

_MESSAGE_ID = re.compile(r"<[^<>]+>")
_BLANK_LINES = re.compile(r"\n{3,}")
_NEWLINES = re.compile(r"\r\n?")
_HTML_BREAKS = {"br", "p", "div", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6"}
_HTML_SKIPPED = {"script", "style"}


class MalformedEmailError(IntakeError):
    """An `.eml` file that is not an email; the message names the file."""


class FolderSource:
    """Reads every `*.eml` file of one folder (not its subfolders) as `InboundItem`s."""

    name = "folder"

    def __init__(self, folder: Path) -> None:
        if not folder.is_dir():
            raise FileNotFoundError(f"No such folder: {folder}")
        self._folder = folder

    def fetch_new(self) -> Iterator[InboundItem]:
        """Return every email of the folder, ordered by file name."""
        paths = sorted(p for p in self._folder.glob("*.eml") if p.is_file())
        for path in paths:
            yield parse_eml(path, source=self.name)


def parse_eml(path: Path, *, source: str) -> InboundItem:
    """Turn one `.eml` file into an `InboundItem`.

    Raises:
        MalformedEmailError: the file has no email headers.
    """
    raw = path.read_bytes()
    message = BytesParser(policy=policy.default).parsebytes(raw)
    if not isinstance(message, EmailMessage) or not message.keys():
        raise MalformedEmailError(f"{path.name}: no email headers")

    message_id = _first_id(message.get("Message-ID"))
    in_reply_to = _first_id(message.get("In-Reply-To"))
    references = _all_ids(message.get("References"))
    parts = list(_leaf_parts(message))
    external_id = message_id or "sha256:" + hashlib.sha256(raw).hexdigest()
    return InboundItem(
        source=source,
        external_id=external_id,
        sender=_sender(message),
        received_at=_received_at(message, path),
        body=_body(message),
        thread_key=thread_key(references, in_reply_to, external_id),
        attachments=_attachments(parts),
        message_id=message_id,
        in_reply_to=in_reply_to,
        references=references,
        subject=str(message.get("Subject", "")).strip(),
        headers=tuple((name, str(value)) for name, value in message.items()),
        part_types=tuple(part.get_content_type() for part in message.walk()),
    )


def thread_key(references: tuple[str, ...], in_reply_to: str | None, own_id: str) -> str:
    """The thread root: first References id, else In-Reply-To, else the email's own id."""
    if references:
        return references[0]
    return in_reply_to or own_id


def _all_ids(value: object) -> tuple[str, ...]:
    if value is None:
        return ()
    compact = "".join(str(value).split())
    return tuple(dict.fromkeys(_MESSAGE_ID.findall(compact)))


def _first_id(value: object) -> str | None:
    if value is None:
        return None
    compact = "".join(str(value).split())
    if not compact:
        return None
    ids = _MESSAGE_ID.findall(compact)
    return ids[0] if ids else f"<{compact}>"


def _sender(message: EmailMessage) -> str:
    header = message.get("From")
    addresses = getattr(header, "addresses", ())
    address = str(addresses[0].addr_spec).lower() if addresses else ""
    return address if "@" in address else ""


def _received_at(message: EmailMessage, path: Path) -> datetime:
    header = message.get("Date")
    sent = getattr(header, "datetime", None)
    if isinstance(sent, datetime):
        if sent.tzinfo is None:
            return sent.replace(tzinfo=UTC)
        return sent.astimezone(UTC)
    return datetime.fromtimestamp(path.stat().st_mtime, tz=UTC)


def _body(message: EmailMessage) -> str:
    texts = list(_body_candidates(message))
    for part in texts:
        if part.get_content_subtype() == "plain":
            return _text(part)
    for part in texts:
        if part.get_content_subtype() == "html":
            return _html_to_text(_text(part))
    return ""


def _body_candidates(part: EmailMessage) -> Iterator[EmailMessage]:
    """Text parts that can be the body: no attachments, only the root of multipart/related."""
    if _is_attachment(part):
        return
    if not part.is_multipart():
        if part.get_content_maintype() == "text":
            yield part
        return
    subparts = [sub for sub in part.iter_parts() if isinstance(sub, EmailMessage)]
    if part.get_content_type() == "multipart/related":
        subparts = _related_root(part, subparts)
    for sub in subparts:
        yield from _body_candidates(sub)


def _related_root(part: EmailMessage, subparts: list[EmailMessage]) -> list[EmailMessage]:
    start = part.get_param("start")
    if isinstance(start, str):
        for sub in subparts:
            if sub.get("Content-ID", "").strip() == start.strip():
                return [sub]
    return subparts[:1]


def _text(part: MIMEPart) -> str:
    """Text of a part by its charset; an unknown charset falls back to UTF-8 with replacement."""
    try:
        text = str(part.get_content())
    except LookupError:
        payload = part.get_payload(decode=True)
        text = payload.decode("utf-8", errors="replace") if isinstance(payload, bytes) else ""
    return _NEWLINES.sub("\n", text)


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.chunks: list[str] = []
        self._skipping = 0
        self._in_head = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _HTML_SKIPPED:
            self._skipping += 1
        elif tag == "head":
            self._in_head = True
        elif tag == "body":
            self._in_head = False  # </head> may be omitted
        elif tag in _HTML_BREAKS:
            self._line_break()

    def handle_endtag(self, tag: str) -> None:
        if tag in _HTML_SKIPPED and self._skipping:
            self._skipping -= 1
        elif tag == "head":
            self._in_head = False
        elif tag in _HTML_BREAKS:
            self._line_break()

    def handle_data(self, data: str) -> None:
        if not self._skipping and not self._in_head:
            self.chunks.append(data)

    def _line_break(self) -> None:
        if self.chunks and not self.chunks[-1].endswith("\n"):
            self.chunks.append("\n")


def _html_to_text(html: str) -> str:
    extractor = _TextExtractor()
    extractor.feed(html)
    extractor.close()
    return _BLANK_LINES.sub("\n\n", "".join(extractor.chunks)).strip()


def _leaf_parts(part: EmailMessage) -> Iterator[EmailMessage]:
    """Parts in order; a forwarded email or a container sent as a file stays one part."""
    if not part.is_multipart() or part.get_content_type() == "message/rfc822":
        yield part
        return
    if _is_attachment(part):
        yield part
        return
    for sub in part.iter_parts():
        if isinstance(sub, EmailMessage):
            yield from _leaf_parts(sub)


def _is_attachment(part: EmailMessage) -> bool:
    return (
        part.get_content_type() == "message/rfc822"
        or part.get_content_disposition() == "attachment"
        or bool(part.get_filename())
    )


def _attachments(parts: list[EmailMessage]) -> tuple[Attachment, ...]:
    files = [part for part in parts if _is_attachment(part)]
    return tuple(_attachment(part, number) for number, part in enumerate(files, start=1))


def _attachment(part: EmailMessage, number: int) -> Attachment:
    content_type = part.get_content_type()
    if content_type == "message/rfc822":
        inner = part.get_payload(0)
        content = inner.as_bytes(policy=policy.default) if isinstance(inner, Message) else b""
        extension = ".eml"
    elif part.is_multipart():
        content = part.as_bytes(policy=policy.default)
        extension = mimetypes.guess_extension(content_type) or ".bin"
    else:
        payload = part.get_payload(decode=True)
        content = payload if isinstance(payload, bytes) else b""
        extension = mimetypes.guess_extension(content_type) or ".bin"
    filename = part.get_filename() or f"attachment-{number}{extension}"
    return Attachment(filename=filename, content_type=content_type, content=content)
