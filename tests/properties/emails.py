"""Hypothesis strategies that build raw `.eml` bytes: headers, MIME trees, encodings, junk.

The generators aim at what mail servers really send and at what breaks parsers: encoded
words with unknown charsets or NUL bytes, malformed Message-IDs, folded and empty headers,
nested multiparts with odd boundaries, transfer encodings that do not decode, dates at the
edge of the calendar, and plain garbage bytes.
"""

import base64
import quopri
from dataclasses import dataclass

from hypothesis import strategies as st

CRLF = b"\r\n"

SIGNAL_HEADERS = (
    "Auto-Submitted",
    "X-Autoreply",
    "X-Autorespond",
    "Precedence",
    "List-Id",
    "List-Unsubscribe",
)
"""Header names the code filter treats as auto-reply or mailing signs."""

ADDRESS_HEADERS = ("From", "To", "Cc", "Reply-To")

KNOWN_NAMES = (
    *ADDRESS_HEADERS,
    "Subject",
    "Date",
    "Message-ID",
    "In-Reply-To",
    "References",
    "Return-Path",
    "Received",
    "X-Mailer",
    "Thread-Topic",
    *SIGNAL_HEADERS,
)

CHARSETS = ("utf-8", "iso-8859-1", "windows-1251", "us-ascii", "x-unknown", "utf-16", "")

# Printable text with some unicode; the email parser is fed bytes, so any character goes.
_TEXT = st.text(
    alphabet=st.characters(codec="utf-8", exclude_categories=["Cs"]),
    max_size=40,
)
_ASCII = st.text(alphabet=st.characters(min_codepoint=0x21, max_codepoint=0x7E), max_size=30)
_PLAIN_ASCII = _ASCII.filter(lambda s: "=?" not in s)
"""ASCII without encoded words, which could decode to NUL."""
_TOKEN_CHARS = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_"
_TOKEN = st.text(alphabet=_TOKEN_CHARS, min_size=1)
_SHORT_TOKEN = st.text(alphabet=_TOKEN_CHARS, min_size=1, max_size=40)
"""A token for the well-formed email: short enough for every contract limit."""


@st.composite
def encoded_word(draw: st.DrawFn, *, line_breaks: bool = True) -> str:
    """An RFC 2047 encoded word, sometimes with an unknown charset or bytes that do not decode.

    With `line_breaks=False` the decoded bytes never hold CR or LF.
    """
    charset = draw(st.sampled_from(CHARSETS))
    raw = draw(st.one_of(_TEXT.map(str.encode), st.binary(max_size=20)))
    if not line_breaks:
        raw = raw.replace(b"\r", b"").replace(b"\n", b"")
    if draw(st.booleans()):
        return f"=?{charset}?b?{base64.b64encode(raw).decode()}?="
    return f"=?{charset}?q?{quopri.encodestring(raw, header=True).decode()}?="


@st.composite
def message_id(draw: st.DrawFn) -> str:
    """A Message-ID value: well-formed, malformed (`<abc`, `abc>`, `abc`) or several ids."""
    local = draw(_ASCII.filter(lambda s: "<" not in s and ">" not in s))
    domain = draw(_TOKEN)
    good = f"<{local}@{domain}>"
    return draw(
        st.sampled_from(
            [
                good,
                f"<{local}",
                f"{local}>",
                local,
                f"<{local}@{domain}> <x@{domain}>",
                f"  {good}  ",
                f"<{local}\r\n @{domain}>",
                "<>",
                "",
            ]
        )
    )


@st.composite
def email_date(draw: st.DrawFn) -> str:
    """A Date value, from ordinary to the calendar's edges and outright nonsense.

    Year 9999 is left out: a time late on 31 Dec 9999 west of UTC is a known crash, pinned
    by its own test, and would hide every other failure of the properties that use this.
    """
    year = draw(st.sampled_from([1, 70, 1900, 1970, 2026, 2038, 9998, 99999]))
    day = draw(st.integers(0, 32))
    hour = draw(st.integers(0, 25))
    offset = draw(st.sampled_from(["+0000", "-0500", "+1400", "-1200", "+9999", "GMT", ""]))
    if draw(st.integers(0, 9)) == 0:
        return draw(_TEXT)
    return f"Mon, {day} Dec {year} {hour:02d}:59:59 {offset}".strip()


@st.composite
def ordinary_date(draw: st.DrawFn) -> str:
    """A well-formed Date between 1971 and 2099."""
    year = draw(st.integers(1971, 2099))
    day = draw(st.integers(1, 28))
    offset = draw(st.sampled_from(["+0000", "-0500", "+1400", "-1200"]))
    return f"Mon, {day} Feb {year} 12:00:00 {offset}"


def header_value(name: str) -> st.SearchStrategy[str]:
    """A plausible or hostile value for a header of the given name."""
    common: st.SearchStrategy[str] = st.one_of(_TEXT, _ASCII, encoded_word(), st.just(""))
    if name in ("Message-ID", "In-Reply-To"):
        return message_id()
    if name == "References":
        return st.lists(message_id(), max_size=4).map(" ".join)
    if name == "Date":
        return email_date()
    if name in ADDRESS_HEADERS:
        # An encoded CR or LF in an address header is a known crash with its own test; here
        # it would hide every other failure.
        word = encoded_word(line_breaks=False)
        address = st.builds(lambda a, b: f"{a}@{b}.example", _TOKEN, _TOKEN)
        return st.one_of(
            address,
            st.builds(lambda n, a: f"{n} <{a}>", st.one_of(_TEXT, word), address),
            st.just("undisclosed-recipients:;"),
            st.just("<>"),
            _TEXT,
            _ASCII,
            word,
        )
    if name in SIGNAL_HEADERS:
        return st.one_of(
            st.sampled_from(["auto-replied", "no", "bulk", "list", "junk", "auto_reply", "yes"]),
            common,
        )
    return common


@st.composite
def header(draw: st.DrawFn) -> tuple[str, str]:
    """One top-level header: a known name or a random token, with a value for it."""
    name = draw(st.one_of(st.sampled_from(KNOWN_NAMES), _TOKEN.map(lambda t: "X-" + t)))
    return name, draw(header_value(name))


@dataclass(frozen=True, slots=True)
class Leaf:
    """A non-multipart MIME part."""

    content_type: str
    charset: str
    encoding: str
    disposition: str
    filename: str
    payload: bytes


@dataclass(frozen=True, slots=True)
class Multi:
    """A multipart MIME part."""

    subtype: str
    boundary: str
    parts: tuple["Leaf | Multi", ...]
    extra_params: str


Part = Leaf | Multi

LEAF_TYPES = (
    "text/plain",
    "text/html",
    "application/pdf",
    "application/octet-stream",
    "image/png",
    "message/delivery-status",
    "message/rfc822",
    "text/rfc822-headers",
    "bogus",
)


@st.composite
def leaf(draw: st.DrawFn) -> Leaf:
    """A leaf part: any type, charset and transfer encoding, maybe an attachment."""
    return Leaf(
        content_type=draw(st.sampled_from(LEAF_TYPES)),
        charset=draw(st.sampled_from(CHARSETS)),
        encoding=draw(
            st.sampled_from(["", "7bit", "8bit", "base64", "quoted-printable", "x-uuencode"])
        ),
        disposition=draw(st.sampled_from(["", "inline", "attachment", "attachment; size=x"])),
        filename=draw(st.one_of(st.just(""), _TEXT, encoded_word(), st.just("../../x.pdf"))),
        payload=draw(st.one_of(_TEXT.map(str.encode), st.binary(max_size=60))),
    )


def mime_tree() -> st.SearchStrategy[Part]:
    """A MIME tree up to a few levels deep."""
    return st.recursive(
        leaf(),
        lambda children: st.builds(
            Multi,
            subtype=st.sampled_from(["mixed", "alternative", "related", "report", "x-odd"]),
            boundary=st.one_of(_TOKEN, st.just(""), st.just("same")),
            parts=st.lists(children, max_size=4).map(tuple),
            extra_params=st.sampled_from(
                ["", "; report-type=delivery-status", '; start="<a@b>"', "; report-type"]
            ),
        ),
        max_leaves=8,
    )


def _encode_payload(part: Leaf) -> bytes:
    if part.encoding == "base64":
        return base64.encodebytes(part.payload)
    if part.encoding == "quoted-printable":
        return quopri.encodestring(part.payload)
    return part.payload


def render_part(part: Part) -> bytes:
    """Content headers, a blank line and the body of one part."""
    if isinstance(part, Multi):
        head = f"Content-Type: multipart/{part.subtype}"
        if part.boundary:
            head += f'; boundary="{part.boundary}"'
        head += part.extra_params
        delimiter = b"--" + part.boundary.encode()
        body = b"preamble" + CRLF
        for sub in part.parts:
            body += delimiter + CRLF + render_part(sub) + CRLF
        body += delimiter + b"--" + CRLF
        return head.encode() + CRLF + CRLF + body
    head = f"Content-Type: {part.content_type}"
    if part.charset:
        head += f"; charset={part.charset}"
    lines = [head]
    if part.encoding:
        lines.append(f"Content-Transfer-Encoding: {part.encoding}")
    if part.disposition or part.filename:
        disposition = part.disposition or "attachment"
        if part.filename:
            disposition += f'; filename="{part.filename}"'
        lines.append(f"Content-Disposition: {disposition}")
    return "\r\n".join(lines).encode() + CRLF + CRLF + _encode_payload(part)


def render_email(headers: list[tuple[str, str]], body: Part) -> bytes:
    """A whole email: top-level headers, then the MIME tree's content headers and body."""
    top = b"".join(
        name.encode() + b": " + value.encode("utf-8", errors="surrogateescape") + CRLF
        for name, value in headers
    )
    return top + render_part(body)


@st.composite
def eml_bytes(draw: st.DrawFn) -> bytes:
    """A raw email: structured, structured then damaged, or garbage."""
    headers = draw(st.lists(header(), max_size=12))
    raw = render_email(headers, draw(mime_tree()))
    damage = draw(st.sampled_from(["none", "none", "none", "truncate", "splice", "garbage"]))
    if damage == "truncate":
        return raw[: draw(st.integers(0, len(raw)))]
    if damage == "splice":
        at = draw(st.integers(0, len(raw)))
        return raw[:at] + draw(st.binary(min_size=1, max_size=20)) + raw[at:]
    if damage == "garbage":
        return draw(st.binary(max_size=200))
    return raw


@st.composite
def well_formed_eml(draw: st.DrawFn) -> bytes:
    """An email that respects the intake contract: valid ids, short fields, no NUL, sane date."""
    own = draw(_SHORT_TOKEN)
    names = ["From", "To", "Subject", "Date", "Message-ID"]
    values = [
        f"{draw(_SHORT_TOKEN)}@{draw(_SHORT_TOKEN)}.example",
        "intake@funder.example",
        draw(_PLAIN_ASCII),
        draw(ordinary_date()),
        f"<{own}@mail.example>",
    ]
    headers = list(zip(names, values, strict=True))
    if draw(st.booleans()):
        headers.append(("In-Reply-To", f"<{draw(_SHORT_TOKEN)}@mail.example>"))
    if draw(st.booleans()):
        refs = draw(st.lists(_SHORT_TOKEN, min_size=1, max_size=3))
        headers.append(("References", " ".join(f"<{r}@mail.example>" for r in refs)))
    extra = draw(
        st.lists(st.tuples(_SHORT_TOKEN.map(lambda t: "X-" + t), _PLAIN_ASCII), max_size=4)
    )
    headers.extend(extra)
    leaves = st.builds(
        Leaf,
        content_type=st.sampled_from(["text/plain", "text/html", "application/pdf"]),
        charset=st.sampled_from(["utf-8", "iso-8859-1", ""]),
        encoding=st.sampled_from(["", "base64", "quoted-printable"]),
        disposition=st.sampled_from(["", "attachment"]),
        filename=_SHORT_TOKEN.map(lambda t: t + ".pdf") | st.just(""),
        payload=_ASCII.map(str.encode),
    )
    tree = st.recursive(
        leaves,
        lambda children: st.builds(
            Multi,
            subtype=st.sampled_from(["mixed", "alternative"]),
            boundary=_SHORT_TOKEN.map(lambda t: "b-" + t),
            parts=st.lists(children, min_size=1, max_size=3).map(tuple),
            extra_params=st.just(""),
        ),
        max_leaves=5,
    )
    return render_email(headers, draw(tree))
