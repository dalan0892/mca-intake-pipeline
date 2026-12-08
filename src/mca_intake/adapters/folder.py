"""A folder of `.eml` files as a source, used by tests and evals.

Pure parsing: no database and no network. The folder is read without state, so every
`fetch_new()` returns every email in it; the API drops what it has seen before.

Every item fits the contract of the intake API (`POST /inbound`): a bare Message-ID without
angle brackets or whitespace is wrapped in them; a Message-ID or a reply id
that is not one `<...>` without whitespace, or is longer than 998 bytes, is left out (an email
without a valid Message-ID is keyed by the hash of its file); a header the standard library
cannot parse keeps its raw text (an unreadable `From` gives no sender, an unreadable `Date` the
file time); text fields are cut to the contract's limits and lose their NUL characters.
An image the email's HTML shows by its `Content-ID` (`cid:...`), such as a logo in a
signature, is not an attachment unless its disposition says `attachment`.
An attached email (`message/rfc822`) is kept as the exact bytes of its body in the file when
its place there is certain; otherwise it is written out again from its parsed form, and those
bytes can differ from the file. A returned email or its headers inside a `multipart/report`
(a bounce) is not an attachment.
"""

import hashlib
import mimetypes
import re
from collections.abc import Iterable, Iterator
from datetime import UTC, datetime
from email import policy
from email.errors import MessageError
from email.message import EmailMessage, Message, MIMEPart
from email.parser import BytesParser
from email.policy import EmailPolicy
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote

from mca_intake.adapters.base import Attachment, InboundItem, SourceReject
from mca_intake.errors import IntakeError

MALFORMED_EMAIL = "malformed_email"
"""Reason of a `SourceReject` for a file that is not an email."""

SUBJECT_LIMIT = 10_000
SENDER_LIMIT = 320
BODY_LIMIT = 5_000_000
HEADER_NAME_LIMIT = 255
HEADER_VALUE_LIMIT = 100_000
HEADER_COUNT_LIMIT = 1000
REFERENCES_LIMIT = 500
ID_BYTES_LIMIT = 998
ATTACHMENT_LIMIT = 200
FILENAME_LIMIT = 255
KEPT_EXTENSION_LIMIT = 16
CONTENT_TYPE_LIMIT = 255

# What the standard library raises on malformed headers and parts, depending on the version.
_PARSE_ERRORS = (
    LookupError,
    ValueError,
    OverflowError,
    TypeError,
    AttributeError,
    AssertionError,
    NameError,  # UnboundLocalError inside the address parser of some versions
    MessageError,
)
_VALID_ID = re.compile(r"<[^<>\s\x00]+>")
_ID_TOKEN = re.compile(r"<[^<>]*>")
_NOT_BARE = re.compile(r"[<>\s\x00]")
_BLANK_LINES = re.compile(r"\n{3,}")
_NEWLINES = re.compile(r"\r\n?")
_LINE_BREAKS = re.compile(r"[\r\n]")
_CSS_CID = re.compile(r"url\(\s*(?:[\"']\s*)?cid:([^\s\"'()]+)", re.IGNORECASE)
_CID_SCHEME = "cid:"
_RESOURCE_ATTRIBUTES = frozenset({"src", "background", "poster"})
_DEFAULT_TYPE = "text/plain"
_UNKNOWN_TYPE = "application/octet-stream"
_HTML_BREAKS = {"br", "p", "div", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6"}
_HTML_SKIPPED = {"script", "style"}
_RETURNED_TYPES = frozenset(
    {"message/rfc822", "message/global", "text/rfc822-headers", "message/global-headers"}
)
_REPORT_TYPE = "multipart/report"
_ATTACHED_EMAIL_TYPE = "message/rfc822"
# What the standard library parser takes for a header line (`email.feedparser.headerRE`).
_HEADER_LINE = re.compile(rb"From |[\x21-\x39\x3b-\x7e]*:|[\t ]")
_LINE_ENDS = (b"\r\n", b"\n", b"\r")


class _TolerantPolicy(EmailPolicy):
    """The default policy, but a header the standard library cannot parse stays its raw text.

    The parser itself reads `Content-Type` and friends through this, so without it one bad
    header would fail the whole file.
    """

    def header_fetch_parse(self, name: str, value: str) -> str:
        try:
            parsed: str = super().header_fetch_parse(name, value)  # a header object, a str
        except _PARSE_ERRORS:
            return _from_raw(value)
        return parsed


_POLICY = _TolerantPolicy()


class MalformedEmailError(IntakeError):
    """An `.eml` file that is not an email; the message names the file."""


class FolderSource:
    """Reads every `*.eml` file of one folder (not its subfolders) as `InboundItem`s."""

    name = "folder"

    def __init__(self, folder: Path) -> None:
        if not folder.is_dir():
            raise FileNotFoundError(f"No such folder: {folder}")
        self._folder = folder

    def fetch_new(self) -> Iterator[InboundItem | SourceReject]:
        """Return every email of the folder, ordered by file name.

        A file that is not an email comes as a `SourceReject` (`malformed_email`, keyed by the
        file name) in its place.
        """
        paths = sorted(p for p in self._folder.glob("*.eml") if p.is_file())
        for path in paths:
            yield self._read(path)

    def _read(self, path: Path) -> InboundItem | SourceReject:
        try:
            return parse_eml(path, source=self.name)
        except MalformedEmailError:
            return SourceReject(source=self.name, external_id=path.name, reason=MALFORMED_EMAIL)


def parse_eml(path: Path, *, source: str) -> InboundItem:
    """Turn one `.eml` file into an `InboundItem` that fits the intake API contract.

    Raises:
        MalformedEmailError: the file has no email headers; nothing else is raised for the
            content of the file.
    """
    raw = path.read_bytes()
    message = BytesParser(policy=_POLICY).parsebytes(raw)
    if not isinstance(message, EmailMessage) or not message.keys():
        raise MalformedEmailError(f"{path.name}: no email headers")

    message_id = _valid_id(_bracketed(_raw_header(message, "Message-ID")))
    in_reply_to = next(iter(_ids(_raw_header(message, "In-Reply-To"))), None)
    references = _ids(_raw_header(message, "References"))[:REFERENCES_LIMIT]
    headers = _headers(message)
    external_id = message_id or "sha256:" + hashlib.sha256(raw).hexdigest()
    return InboundItem(
        source=source,
        external_id=external_id,
        sender=_sender(message),
        received_at=_received_at(message, path),
        body=_clean(_body(message))[:BODY_LIMIT],
        thread_key=thread_key(references, in_reply_to, external_id),
        attachments=_attachments(list(_leaf_parts(message)), _attached_email_bytes(message, raw)),
        message_id=message_id,
        in_reply_to=in_reply_to,
        references=references,
        subject=_subject(headers),
        headers=_limited_headers(headers),
        part_types=tuple(_content_type(part) for part in message.walk()),
        raw=raw,
    )


def thread_key(references: tuple[str, ...], in_reply_to: str | None, own_id: str) -> str:
    """The thread root: first References id, else In-Reply-To, else the email's own id."""
    if references:
        return references[0]
    return in_reply_to or own_id


def _as_text(value: str) -> str:
    """Valid Unicode: bytes the parser kept as surrogates are read as UTF-8 with replacement."""
    try:
        return value.encode("utf-8", "surrogateescape").decode("utf-8", "replace")
    except UnicodeEncodeError:
        return value.encode("utf-8", "surrogatepass").decode("utf-8", "replace")


def _clean(text: str) -> str:
    """Text the intake API accepts: valid Unicode without NUL characters."""
    return _as_text(text).replace("\x00", "")


def _from_raw(value: str) -> str:
    """A raw header value as one line of text, undecoded."""
    return _LINE_BREAKS.sub("", _as_text(value))


def _raw_header(message: Message, name: str) -> str | None:
    """The raw text of the first header called `name`, without parsing it."""
    wanted = name.lower()
    for key, value in message.raw_items():
        if key.lower() == wanted:
            return _from_raw(str(value))
    return None


def _valid_id(value: str | None) -> str | None:
    """`value` when it is one message id the intake API accepts, else `None`."""
    if value is None:
        return None
    candidate = value.strip()
    if not _VALID_ID.fullmatch(candidate) or len(candidate.encode()) > ID_BYTES_LIMIT:
        return None
    return candidate


def _bracketed(value: str | None) -> str | None:
    """A bare Message-ID (`local@domain`, no brackets, whitespace or NUL) wrapped in `<...>`."""
    if value is None:
        return None
    candidate = value.strip()
    if candidate and not _NOT_BARE.search(candidate):
        return f"<{candidate}>"
    return candidate


def _ids(value: str | None) -> tuple[str, ...]:
    """The valid message ids of a header in their order, without repeats."""
    if value is None:
        return ()
    found = (_valid_id(token) for token in _ID_TOKEN.findall(value))
    return tuple(dict.fromkeys(own_id for own_id in found if own_id is not None))


def _headers(message: Message) -> list[tuple[str, str]]:
    """Every top-level header in order, decoded (raw when unreadable), without NUL characters."""
    return [
        (_clean(name), _clean(str(_POLICY.header_fetch_parse(name, str(raw)))))
        for name, raw in message.raw_items()
    ]


def _limited_headers(headers: Iterable[tuple[str, str]]) -> tuple[tuple[str, str], ...]:
    """Headers within the contract: no empty or overlong name, values cut, the first 1000."""
    kept = [
        (name, value[:HEADER_VALUE_LIMIT])
        for name, value in headers
        if name and len(name) <= HEADER_NAME_LIMIT
    ]
    return tuple(kept[:HEADER_COUNT_LIMIT])


def _subject(headers: Iterable[tuple[str, str]]) -> str:
    subject = next((value for name, value in headers if name.lower() == "subject"), "")
    return subject.strip()[:SUBJECT_LIMIT]


def _sender(message: EmailMessage) -> str:
    try:
        addresses = getattr(message.get("From"), "addresses", ())
        address = str(addresses[0].addr_spec).lower() if addresses else ""
    except _PARSE_ERRORS:
        return ""
    address = _clean(address)
    return address if "@" in address and len(address) <= SENDER_LIMIT else ""


def _sent_at(message: EmailMessage) -> datetime | None:
    """The `Date` header in UTC; `None` when missing, unreadable or past the calendar in UTC."""
    try:
        sent = getattr(message.get("Date"), "datetime", None)
        if not isinstance(sent, datetime):
            return None
        return sent.replace(tzinfo=UTC) if sent.tzinfo is None else sent.astimezone(UTC)
    except _PARSE_ERRORS:
        return None


def _received_at(message: EmailMessage, path: Path) -> datetime:
    return _sent_at(message) or datetime.fromtimestamp(path.stat().st_mtime, tz=UTC)


def _content_type(part: Message) -> str:
    """The lowercase MIME type of a part; `text/plain` when its header cannot be read."""
    try:
        return part.get_content_type()
    except _PARSE_ERRORS:
        return _DEFAULT_TYPE


def _body(message: EmailMessage) -> str:
    """The plain text body, else the html body as text; empty when no part can be read."""
    try:
        texts = [(_content_type(part), part) for part in _body_candidates(message)]
        for content_type, part in texts:
            if content_type == "text/plain":
                return _text(part)
        for content_type, part in texts:
            if content_type == "text/html":
                return _html_to_text(_text(part))
    except _PARSE_ERRORS:
        return ""
    return ""


def _body_candidates(part: EmailMessage) -> Iterator[EmailMessage]:
    """Text parts that can be the body: no attachments, only the root of multipart/related."""
    if _is_attachment(part):
        return
    if not part.is_multipart():
        if _content_type(part).startswith("text/"):
            yield part
        return
    subparts = [sub for sub in part.iter_parts() if isinstance(sub, EmailMessage)]
    if _content_type(part) == "multipart/related":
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
    except _PARSE_ERRORS:
        text = _payload(part).decode("utf-8", errors="replace")
    return _NEWLINES.sub("\n", text)


def _payload(part: Message) -> bytes:
    """The decoded content of a single part; empty when it cannot be decoded."""
    try:
        payload = part.get_payload(decode=True)
    except _PARSE_ERRORS:
        return b""
    return payload if isinstance(payload, bytes) else b""


def _serialized(message: Message) -> bytes:
    """A message or part as bytes; the legacy policy when its headers cannot be folded."""
    for chosen in (_POLICY, policy.compat32):
        try:
            return message.as_bytes(policy=chosen)
        except _PARSE_ERRORS:
            continue
    return b""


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


def _leaf_parts(part: EmailMessage, *, in_report: bool = False) -> Iterator[EmailMessage]:
    """Parts in order; a forwarded email or a container sent as a file stays one part.

    A returned email or its headers anywhere inside a `multipart/report` is left out.
    """
    content_type = _content_type(part)
    if in_report and content_type in _RETURNED_TYPES:
        return
    if not part.is_multipart() or content_type == _ATTACHED_EMAIL_TYPE or _is_attachment(part):
        yield part
        return
    in_report = in_report or content_type == _REPORT_TYPE
    for sub in part.iter_parts():
        if isinstance(sub, EmailMessage):
            yield from _leaf_parts(sub, in_report=in_report)


def _attached_email_bytes(message: EmailMessage, raw: bytes) -> dict[int, bytes]:
    """The body bytes in the file of each attached email, keyed by the `id()` of its part.

    An attached email whose place in the file cannot be found with certainty is not listed.
    """
    return {id(part): body for part, body in _raw_attached_emails(message, raw)}


def _raw_attached_emails(part: Message, entity: bytes) -> Iterator[tuple[Message, bytes]]:
    """Each `message/rfc822` part with its body as it stands in `entity`, the part's bytes.

    The raw bytes are split as the standard library parser splits them; only a multipart is
    split at its boundary, and one whose pieces are ambiguous or do not match the parsed parts
    in number is not searched further.
    """
    body = _entity_body(entity)
    if _content_type(part) == _ATTACHED_EMAIL_TYPE:
        yield part, body
        return
    if not part.is_multipart() or not _content_type(part).startswith("multipart/"):
        return
    subparts = part.get_payload()
    boundary = _boundary(part)
    if not isinstance(subparts, list) or boundary is None:
        return
    pieces = _multipart_pieces(body, boundary)
    if pieces is None or len(pieces) != len(subparts):
        return
    for sub, piece in zip(subparts, pieces, strict=True):
        if isinstance(sub, Message):
            yield from _raw_attached_emails(sub, piece)


def _boundary(part: Message) -> bytes | None:
    """The multipart boundary of a part as bytes; `None` when it has none or it is unreadable."""
    try:
        boundary = part.get_boundary()
        return None if boundary is None else boundary.encode("utf-8", "surrogateescape")
    except (*_PARSE_ERRORS, UnicodeError):
        return None


def _entity_body(entity: bytes) -> bytes:
    """What follows the headers of a raw part and the blank line after them."""
    offset = 0
    for line in entity.splitlines(keepends=True):
        if line in _LINE_ENDS:
            return entity[offset + len(line) :]
        if not _HEADER_LINE.match(line):
            return entity[offset:]
        offset += len(line)
    return b""


def _multipart_pieces(body: bytes, boundary: bytes) -> list[bytes] | None:
    """The raw parts of a multipart body: between its delimiter lines, preamble and epilogue cut.

    The line break before a delimiter line belongs to the delimiter, not to the part. `None`
    when a delimiter line directly follows another: the standard library parser does not split
    such a body at every delimiter, so its parts cannot be matched with certainty.
    """
    delimiter = re.compile(rb"--" + re.escape(boundary) + rb"(--)?[ \t]*(?:\r\n|\n|\r)?")
    pieces: list[bytes] = []
    start: int | None = None
    offset = 0
    for line in body.splitlines(keepends=True):
        found = delimiter.fullmatch(line)
        if found and start == offset:
            return None
        if found and start is not None:
            pieces.append(_without_line_end(body[start:offset]))
        if found:
            start = None if found.group(1) else offset + len(line)
        offset += len(line)
        if found and start is None:
            return pieces
    if start is not None:
        pieces.append(body[start:])
    return pieces


def _without_line_end(piece: bytes) -> bytes:
    for line_end in _LINE_ENDS:
        if piece.endswith(line_end):
            return piece[: -len(line_end)]
    return piece


def _is_attachment(part: EmailMessage) -> bool:
    if _content_type(part) == _ATTACHED_EMAIL_TYPE:
        return True
    try:
        return part.get_content_disposition() == "attachment" or bool(part.get_filename())
    except _PARSE_ERRORS:
        # A leaf we cannot read is kept as a file, never dropped; a container is opened up.
        return not part.is_multipart()


def _attachments(
    parts: list[EmailMessage], email_bytes: dict[int, bytes]
) -> tuple[Attachment, ...]:
    cids = _referenced_cids(parts)
    files = [part for part in parts if _is_attachment(part) and not _is_shown_image(part, cids)][
        :ATTACHMENT_LIMIT
    ]
    return tuple(
        _attachment(part, number, email_bytes.get(id(part)))
        for number, part in enumerate(files, start=1)
    )


def _referenced_cids(parts: list[EmailMessage]) -> frozenset[str]:
    """The `cid:` addresses, decoded, that the HTML parts of the email load as resources."""
    html_parts = (
        part for part in parts if _content_type(part) == "text/html" and not _is_attachment(part)
    )
    return frozenset(
        unquote(address) for part in html_parts for address in _cid_resources(_text(part))
    )


class _CidCollector(HTMLParser):
    """Collects the `cid:` addresses an HTML document loads: `src`-like attributes, CSS `url()`."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.addresses: list[str] = []
        self._in_style = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "style":
            self._in_style = True
        for name, value in attrs:
            if value is None:
                continue
            if name in _RESOURCE_ATTRIBUTES:
                self._add_source(value.strip())
            elif name == "style":
                self.addresses.extend(_CSS_CID.findall(value))

    def handle_endtag(self, tag: str) -> None:
        if tag == "style":
            self._in_style = False

    def handle_data(self, data: str) -> None:
        if self._in_style:
            self.addresses.extend(_CSS_CID.findall(data))

    def _add_source(self, value: str) -> None:
        if value[: len(_CID_SCHEME)].lower() == _CID_SCHEME:
            self.addresses.append(value[len(_CID_SCHEME) :])


def _cid_resources(html: str) -> list[str]:
    """The `cid:` addresses, HTML character references decoded, that an HTML document loads.

    HTML that cannot be parsed refers to nothing, so every image of the email stays an attachment.
    """
    collector = _CidCollector()
    try:
        collector.feed(html)
        collector.close()
    except _PARSE_ERRORS:
        return []
    return collector.addresses


def _is_shown_image(part: EmailMessage, cids: frozenset[str]) -> bool:
    """An image the HTML shows by its `Content-ID`, not sent with an `attachment` disposition."""
    if not _content_type(part).startswith("image/"):
        return False
    content_id = _content_id(part)
    if not content_id or content_id not in cids:
        return False
    try:
        return part.get_content_disposition() != "attachment"
    except _PARSE_ERRORS:
        return False


def _content_id(part: Message) -> str:
    """The `Content-ID` without its angle brackets and surrounding whitespace; empty if none."""
    value = (_raw_header(part, "Content-ID") or "").strip()
    if value.startswith("<") and value.endswith(">"):
        value = value[1:-1].strip()
    return value


def _attachment(part: EmailMessage, number: int, email_bytes: bytes | None) -> Attachment:
    content_type = _content_type(part)
    content, extension = _attachment_content(part, content_type, email_bytes)
    filename = _clean(_filename(part)) or f"attachment-{number}{extension}"
    return Attachment(
        filename=_limited_filename(filename),
        content_type=_clean(content_type)[:CONTENT_TYPE_LIMIT] or _UNKNOWN_TYPE,
        content=content,
    )


def _attachment_content(
    part: EmailMessage, content_type: str, email_bytes: bytes | None
) -> tuple[bytes, str]:
    """The bytes of an attached file and the extension its generated name would get.

    An attached email is its bytes in the file (`email_bytes`); only when they are unknown is
    it written out again from its parsed form.
    """
    if content_type == _ATTACHED_EMAIL_TYPE:
        if email_bytes is not None:
            return email_bytes, ".eml"
        inner = part.get_payload(0) if part.is_multipart() else None
        return (_serialized(inner) if isinstance(inner, Message) else b""), ".eml"
    extension = mimetypes.guess_extension(content_type) or ".bin"
    if part.is_multipart():
        return _serialized(part), extension
    return _payload(part), extension


def _filename(part: EmailMessage) -> str:
    try:
        return part.get_filename() or ""
    except _PARSE_ERRORS:
        return ""


def _limited_filename(name: str) -> str:
    """`name` cut to 255 characters, keeping an extension of up to 16 characters (dot included)."""
    if len(name) <= FILENAME_LIMIT:
        return name
    dot = name.rfind(".")
    extension = name[dot:] if dot > 0 and len(name) - dot <= KEPT_EXTENSION_LIMIT else ""
    return name[: FILENAME_LIMIT - len(extension)] + extension
