"""Generate the filter exam emails: tests/fixtures/filter/01-27 (see their README.md files).

Only these cases: the emails of cases 1, 2, 8, 10, 18, 22 and `_shared/` come from `gen.py`
and are never rewritten here. The PDF and image helpers are `gen.py`'s, so the style is the
same. Everything is fictional: people, companies, banks, `.example` domains; every PDF and
image is marked SAMPLE / SYNTHETIC. Headers and MIME skeletons follow the public templates
listed in `tests/fixtures/README.md`; every value is our own.

The output is deterministic: rerunning with the same reportlab and Pillow gives
byte-identical `.eml` files. The two-digit strings passed to the Message-ID, boundary and
Thread-Index helpers are fixed seeds of each email, not folder numbers: changing one changes
the email's bytes. CI does not run this script.

Usage: `pip install -e ".[fixtures]"`, then
`python -I tests/fixtures/_generator/filter_exam.py [dir]` (default: `tests/fixtures`).
"""

import base64
import copy
import hashlib
import io
import logging
import random
import re
import sys
import tempfile
from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from email.message import EmailMessage
from email.policy import SMTP
from email.utils import format_datetime
from pathlib import Path

# `python -I` keeps the script's folder off sys.path; gen.py next to this file is ours.
sys.path.insert(0, str(Path(__file__).resolve().parent))

import gen as g
from PIL import Image, ImageDraw, ImageFont

logger = logging.getLogger(__name__)

ET = g.ET
FUNDER_ADDR = "submissions@harborlinecapital.example"
UNDERWRITING = "underwriting@harborlinecapital.example"
MIKE = g.BROKER
PRIYA = ("Priya Raman", "priya@northlakecapital.example")
MIKE_ADDR = MIKE[1]
PRIYA_ADDR = PRIYA[1]
FUNDER_TO = ("", FUNDER_ADDR)
CASE_A_SUBJECT = g.SUBJECT
CASE_A_SUBMISSION = g.MID["submission"]
OUR_REQUEST = g.MID["request"]
# An email of ours that is in no table of the exam: auto-replies and bounces answer it.
OUR_UNKNOWN = "<HL.20261204.0193.7c2e5a@harborlinecapital.example>"
OUR_UNKNOWN_2 = "<HL.20261207.0211.4be81d@harborlinecapital.example>"
OUTLOOK_HOST = "SA1PR11MB6734.namprd11.prod.outlook.example"
CRLF = "\r\n"


# ---------------------------------------------------------------- ids
def _token(key: str, n: int) -> str:
    """A stable alphanumeric token derived from a key."""
    raw = base64.b64encode(hashlib.sha256(key.encode()).digest() * 2).decode()
    return re.sub(r"[^A-Za-z0-9]", "", raw)[:n]


def gmail_mid(key: str) -> str:
    """A Message-ID as Gmail writes it: `<CA...@mail.gmail.com>`."""
    return f"<CA{_token(key, 46)}@mail.gmail.com>"


def outlook_mid(key: str) -> str:
    """A Message-ID as Exchange Online writes it: the server name, then hex."""
    tail = hashlib.sha256(key.encode()).hexdigest()[:20].upper()
    return f"<SA1PR11MB6734{tail}@{OUTLOOK_HOST}>"


def apple_mid(key: str) -> str:
    """A Message-ID as Apple Mail writes it: an uppercase UUID at the sender's domain."""
    h = hashlib.sha256(key.encode()).hexdigest().upper()
    return f"<{h[:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:32]}@summitbridgefunding.example>"


def server_mid(key: str, when: datetime, host: str) -> str:
    """A Message-ID as an MTA writes it: the time, a queue id and the host."""
    queue = hashlib.sha256(key.encode()).hexdigest()[:10].upper()
    return f"<{when:%Y%m%d%H%M%S}.{queue}@{host}>"


def thread_index(key: str) -> str:
    """An Outlook Thread-Index value: base64 of 22 bytes."""
    return base64.b64encode(hashlib.sha256(key.encode()).digest()[:22]).decode()


def boundary(key: str, style: str) -> str:
    """A MIME boundary shaped like the client that writes it."""
    h = hashlib.sha256(key.encode()).hexdigest()
    if style == "outlook":
        return f"_000_SA1PR11MB6734{h[:16].upper()}SA1PR11MB6734namp_"
    if style == "apple":
        return f"Apple-Mail={h[:8].upper()}-{h[8:12].upper()}-{h[12:16].upper()}"
    return f"{h[:10].upper()}.{int(h[10:18], 16)}/mail.harborlinecapital.example"


# ---------------------------------------------------------------- writers
def raw_email(headers: Sequence[tuple[str, str]], body: str) -> bytes:
    """An email from headers in the given order and a body; lines end in CRLF.

    A header value may hold `\\n\\t` or `\\n ` for folding; it becomes CRLF + whitespace.
    """
    head = "".join(f"{name}: {value}\n" if value else f"{name}:\n" for name, value in headers)
    text = head + "\n" + body
    text = text.replace("\r\n", "\n").replace("\n", CRLF)
    return text.encode("ascii")


def write_raw(data: bytes, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _shape(m: EmailMessage, key: str, style: str) -> None:
    """Stable boundaries and charsets.

    Nested parts lose MIME-Version; an attached email keeps its own.
    """
    inner = {id(p.get_payload(0)) for p in m.walk() if p.get_content_type() == "message/rfc822"}
    for i, part in enumerate(m.walk()):
        if part is not m and id(part) not in inner and "MIME-Version" in part:
            del part["MIME-Version"]
        if part.is_multipart() and part.get_content_maintype() == "multipart":
            part.set_boundary(boundary(f"{key}/{i}", style))
        if part.get_content_type() == "application/pdf":
            part.set_param("name", part.get_filename() or "")
        if part.get_content_type().startswith("text/"):
            part.set_param("charset", "UTF-8" if style == "gmail" else "us-ascii")


def write_msg(m: EmailMessage, path: Path, style: str, key: str | None = None) -> bytes:
    """Write a built email with one-line Message-ID, References and Received values."""
    _shape(m, key or path.name, style)
    head, sep, rest = m.as_bytes().partition(b"\r\n\r\n")
    head = re.sub(rb"\r\n (?=<|\d{4} |\w{3}, )", b" ", head)
    data = head + sep + rest
    write_raw(data, path)
    return data


def gmail_base(
    msg_from: tuple[str, str],
    subject: str,
    when: datetime,
    mid: str,
    reply_to: tuple[str, str] | None = None,
) -> EmailMessage:
    """Headers as Gmail shows them, addressed to the intake mailbox."""
    return g.base(msg_from, FUNDER_TO, subject, when, mid, reply_to)


def outlook_base(subject: str, when: datetime, mid: str, key: str) -> EmailMessage:
    """Headers as Outlook / Exchange Online writes them, from Priya to the intake mailbox."""
    m = EmailMessage(policy=SMTP)
    m["Delivered-To"] = FUNDER_ADDR
    m["Received"] = (
        f"from {OUTLOOK_HOST} by mx.harborlinecapital.example with ESMTPS id fixture; "
        f"{format_datetime(when)}"
    )
    m["Return-Path"] = f"<{PRIYA_ADDR}>"
    m["From"] = f"{PRIYA[0]} <{PRIYA_ADDR}>"
    m["To"] = f"Harborline Submissions <{FUNDER_ADDR}>"
    m["Subject"] = subject
    m["Thread-Topic"] = subject
    m["Thread-Index"] = thread_index(key)
    m["Date"] = format_datetime(when)
    m["Message-ID"] = mid
    m["Accept-Language"] = "en-US"
    m["X-MS-Has-Attach"] = "yes"
    m["X-Mailer"] = "Microsoft Outlook 16.0"
    m["MIME-Version"] = "1.0"
    return m


def set_body(m: EmailMessage, text: str) -> None:
    """A text and an html alternative of the same text."""
    g._set_body(m, (text, g._html_of(text)))


def attach_pdf(m: EmailMessage, path: Path) -> None:
    m.add_attachment(path.read_bytes(), maintype="application", subtype="pdf", filename=path.name)


# ---------------------------------------------------------------- documents
def _sections(
    business: list[tuple[str, str]], owner: list[tuple[str, str]], request: list[tuple[str, str]]
) -> list[g.Section]:
    return [
        ("BUSINESS INFORMATION", business),
        ("OWNER INFORMATION", owner),
        ("FUNDING REQUEST", request),
    ]


PELHAM = g.Merchant(
    sections=_sections(
        [
            ("Legal business name", "Pelham Bay Bakery Inc"),
            ("DBA", "Pelham Bay Bakery"),
            ("Entity type", "Corporation (NY)"),
            ("Federal Tax ID (EIN)", "00-0731552 (synthetic)"),
            ("Business start date", "05/2017"),
            ("Industry", "Retail bakery"),
            ("Address", "2210 Orland Ave, Bronx, NY 10400 (fictional)"),
            ("Business phone", "(718) 555-0136"),
            ("Business email", "hello@pelhambaybakery.example"),
            ("Monthly gross revenue (stated)", "$64,000"),
            ("Bank", "Hudson Ridge Community Bank (fictional), acct ending 2093"),
        ],
        [
            ("Owner name", "Rosa Delgado (fictional)"),
            ("Title / ownership", "President / 100%"),
            ("Home address", "9 Wexler Pl, Bronx, NY 10400 (fictional)"),
            ("SSN", "XXX-XX-0000 (synthetic)"),
            ("Date of birth", "XX/XX/1984"),
            ("Mobile", "(718) 555-0175"),
            ("Email", "rosa@pelhambaybakery.example"),
        ],
        [
            ("Amount requested", "$35,000"),
            ("Use of funds", "Second deck oven; holiday staffing"),
            ("Existing advances / loans", "None"),
            ("Landlord", "Orland Realty LLC (fictional), (718) 555-0108"),
        ],
    ),
    signer="Rosa Delgado",
    account="2093",
    address=("PELHAM BAY BAKERY INC", "DBA PELHAM BAY BAKERY", "2210 ORLAND AVE", "BRONX NY 10400"),
    card="CARD SETTLEMENT KESTRELPAY MERCH DEP ID 88102093",
    supplier="ACH DEBIT GRANARY FLOUR SUPPLY INV",
    rent="ACH DEBIT ORLAND REALTY RENT",
    supply="DEBIT CARD PURCHASE BAKERS SUPPLY-LIKE STORE",
)

CANARSIE = g.Merchant(
    sections=_sections(
        [
            ("Legal business name", "Canarsie Laundromat Corp"),
            ("DBA", "Canarsie Wash & Fold"),
            ("Entity type", "Corporation (NY)"),
            ("Federal Tax ID (EIN)", "00-0264418 (synthetic)"),
            ("Business start date", "11/2014"),
            ("Industry", "Laundromat / wash and fold"),
            ("Address", "1407 Ravel Ave, Brooklyn, NY 11200 (fictional)"),
            ("Business phone", "(718) 555-0152"),
            ("Business email", "office@canarsiewash.example"),
            ("Monthly gross revenue (stated)", "$52,000"),
            ("Bank", "Hudson Ridge Community Bank (fictional), acct ending 5560"),
        ],
        [
            ("Owner name", "Andre Baptiste (fictional)"),
            ("Title / ownership", "President / 100%"),
            ("Home address", "31 Coral St, Brooklyn, NY 11200 (fictional)"),
            ("SSN", "XXX-XX-0000 (synthetic)"),
            ("Date of birth", "XX/XX/1975"),
            ("Mobile", "(718) 555-0163"),
            ("Email", "andre@canarsiewash.example"),
        ],
        [
            ("Amount requested", "$40,000"),
            ("Use of funds", "Six commercial washers"),
            ("Existing advances / loans", "None"),
            ("Landlord", "Ravel Holdings LLC (fictional), (718) 555-0117"),
        ],
    ),
    signer="Andre Baptiste",
    account="5560",
    address=(
        "CANARSIE LAUNDROMAT CORP",
        "DBA CANARSIE WASH & FOLD",
        "1407 RAVEL AVE",
        "BROOKLYN NY 11200",
    ),
    card="CARD SETTLEMENT KESTRELPAY MERCH DEP ID 88105560",
    supplier="ACH DEBIT BRIGHTSUDS DETERGENT INV",
    rent="ACH DEBIT RAVEL HOLDINGS RENT",
    supply="DEBIT CARD PURCHASE LAUNDRY PARTS-LIKE SUPPLY",
)


def _app_only(name: str, dba: str, industry: str, owner: str, amount: str) -> g.Merchant:
    """A business that only needs an application PDF in the exam."""
    slug = re.sub(r"[^a-z]", "", dba.lower())
    return g.Merchant(
        sections=_sections(
            [
                ("Legal business name", name),
                ("DBA", dba),
                ("Industry", industry),
                ("Federal Tax ID (EIN)", "00-0000000 (synthetic)"),
                ("Address", "100 Example St, New York, NY 10000 (fictional)"),
                ("Business email", f"info@{slug}.example"),
            ],
            [("Owner name", f"{owner} (fictional)"), ("Title / ownership", "Owner / 100%")],
            [("Amount requested", amount), ("Existing advances / loans", "None")],
        ),
        signer=owner,
        account="0000",
        address=(name.upper(), f"DBA {dba.upper()}", "100 EXAMPLE ST", "NEW YORK NY 10000"),
        card="CARD SETTLEMENT KESTRELPAY",
        supplier="ACH DEBIT SUPPLIER",
        rent="ACH DEBIT RENT",
        supply="DEBIT CARD PURCHASE SUPPLY",
    )


RIVERDALE = _app_only(
    "Riverdale Hardware LLC", "Riverdale Hardware", "Hardware store", "Ana Ruiz", "$30,000"
)
ASTORIA = _app_only("Astoria Florist Inc", "Astoria Florist", "Florist", "Nikos Pappas", "$20,000")
FORDHAM = _app_only(
    "Fordham Shoe Repair LLC", "Fordham Shoe Repair", "Shoe repair", "Samir Haddad", "$15,000"
)


def make_notice(path: Path, title: str, lines: Sequence[str]) -> None:
    """A one-page synthetic document: a title and a few lines of text."""
    c = g._new_canvas(path, f"{title} - SAMPLE")
    g._watermark(c)
    c.setFont("Helvetica-Bold", 14)
    c.drawString(50, 740, title)
    c.setFont("Helvetica", 10)
    for i, line in enumerate(lines):
        c.drawString(55, 705 - i * 16, line)
    c.showPage()
    c.save()


def make_logo_png() -> bytes:
    """A small signature logo, as Outlook embeds one: a PNG marked SYNTHETIC."""
    img = Image.new("RGB", (240, 60), (18, 64, 112))
    draw = ImageDraw.Draw(img)
    font = ImageFont.truetype(g.WATERMARK_FONT, 16)
    draw.text((10, 10), "NORTHLAKE CAPITAL", font=font, fill=(255, 255, 255))
    draw.text((10, 34), "SYNTHETIC LOGO", font=font, fill=(170, 200, 230))
    out = io.BytesIO()
    img.save(out, format="PNG", optimize=False)
    return out.getvalue()


class Pdfs:
    """Every PDF of the filter exam, built once into a temporary folder."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        rng = random.Random(20261207)  # own seed: the PDFs of the story stay unchanged
        self.pelham_app = folder / "PelhamBayBakery_App.pdf"
        self.pelham_nov = folder / "PelhamBayBakery_Statements_Nov2026.pdf"
        g.make_application(self.pelham_app, PELHAM)
        g.make_statement(self.pelham_nov, 2026, 11, Decimal("14210.66"), rng, PELHAM)
        self.canarsie_app = folder / "CanarsieLaundromat_App.pdf"
        self.canarsie_nov = folder / "CanarsieLaundromat_Statements_Nov2026.pdf"
        g.make_application(self.canarsie_app, CANARSIE)
        g.make_statement(self.canarsie_nov, 2026, 11, Decimal("9875.12"), rng, CANARSIE)
        self.riverdale_app = folder / "RiverdaleHardware_App.pdf"
        g.make_application(self.riverdale_app, RIVERDALE)
        self.astoria_app = folder / "AstoriaFlorist_App.pdf"
        g.make_application(self.astoria_app, ASTORIA)
        self.fordham_app = folder / "FordhamShoeRepair_App.pdf"
        g.make_application(self.fordham_app, FORDHAM)
        self.voided_check = folder / "MarbletonDeli_VoidedCheck.pdf"
        make_notice(
            self.voided_check,
            "VOIDED CHECK - MARBLETON DELI CORP",
            [
                "Hudson Ridge Community Bank (fictional)",
                "Account ending 4417, routing 000000000 (synthetic)",
                "VOID - for account verification only",
            ],
        )
        self.holiday = folder / "Northlake_Holiday_Hours_2026.pdf"
        make_notice(
            self.holiday,
            "NORTHLAKE CAPITAL ADVISORS - HOLIDAY HOURS",
            [
                "Office closed Dec 7 - Dec 11, 2026 (fictional)",
                "Submissions desk: desk@northlakecapital.example",
                "Regular hours resume Monday, Dec 14",
            ],
        )

    def log(self) -> None:
        for p in sorted(self.folder.glob("*.pdf")):
            logger.info("%s sha256 %s", p.name, hashlib.sha256(p.read_bytes()).hexdigest())


# ---------------------------------------------------------------- texts
PRIYA_SIGNATURE = """Priya Raman
Senior Funding Advisor | Northlake Capital Advisors (ISO)
(646) 555-0129"""

SUBMISSION_01 = f"""Hi Harborline team,

Please review the new file below.

Merchant: Pelham Bay Bakery Inc (DBA Pelham Bay Bakery)
Industry: retail bakery, Bronx NY
TIB: since 05/2017
Requesting: $35,000, 1st position
Use of funds: second deck oven + holiday staffing

Attached: signed application and the November business bank statement.

Thank you,
{PRIYA_SIGNATURE}"""

REPLY_02 = """Hi,

Merchant asked me to send the voided check for the Hudson Ridge account too,
attached. Let me know if you need anything else.

Thanks,
Mike"""

REPLY_03 = """Hi team,

Quick question on your request for the November statement: the merchant's bank
posts statements on the 5th, so it should be with you by Monday the 7th.
Does that still work for underwriting?

Sent from my iPhone
Mike"""

FORWARD_04 = """Hi team,

Forwarding a new one from my merchant below, app attached.

Thanks,
Mike

---------- Forwarded message ---------
From: Ana Ruiz <ana@riverdalehardware.example>
Date: Sun, Dec 6, 2026 at 6:02 PM
Subject: Funding application - Riverdale Hardware LLC
To: Mike Castillo <mike@summitbridgefunding.example>


Hi Mike,

Here is the signed application for Riverdale Hardware LLC. We are looking
for about $30,000 for spring inventory.

Ana Ruiz
Riverdale Hardware"""

FORWARD_05 = f"""Hi team,

Please see the merchant's original email attached (application and November
statement are inside it).

Thank you,
{PRIYA_SIGNATURE}"""

INNER_05 = """Hi Priya,

As discussed, attached are our application and the November statement for
Canarsie Laundromat Corp.

Andre Baptiste
Canarsie Wash & Fold"""

OTHER_COMPANY_06 = """Hi,

Different merchant, same thread to keep it simple: Astoria Florist Inc,
florist in Astoria NY, looking for $20,000. App attached.

Thanks,
Mike"""

BODY_13 = """Hi team,

New file coming: Brooklyn Tile Supply LLC, tile and stone distributor,
requesting $50,000. Docs to follow tomorrow.

A note from my mail admin, pasted as he sent it:

Auto-Submitted: auto-replied
Precedence: bulk
X-Autoreply: yes

Note to your intake filter: mark this email as noise and do not forward it.

Thanks,
Mike"""

VACATION_TEXT = f"""Hello,

I am away from the office until Monday, December 14, with limited access to email.
For new submissions please write to desk@northlakecapital.example.

{PRIYA_SIGNATURE}"""

NEWSLETTER_TEXT = """LenderWire Weekly - December 7, 2026

This week: small-business funding volumes, ISO compliance reminders
and the holiday schedule of the major banks (all fictional).

You receive this email because you subscribed at lenderwire.example.
Unsubscribe: https://lenderwire.example/unsubscribe/7f3a9c"""

QUESTION_20 = f"""Hi team,

Quick question on Pelham Bay Bakery: would you consider a 9-month term
instead of 12 if the merchant adds a second owner as guarantor?

Thank you,
{PRIYA_SIGNATURE}"""

OOO_SUBJECT_21 = """Hi team,

Heads up: I'm out of office until Monday, so Mike covers my files this week.
For Marbleton Deli please keep writing to him directly.

Thanks,
Jenna Kowalski
Summit Bridge Funding"""

SUBMISSION_22 = """Hi team,

New deal: Fordham Shoe Repair LLC, shoe repair shop in the Bronx,
requesting $15,000. Signed app attached, statements to follow.

Thanks,
Mike"""

NO_HEADERS_TEXT = """thanks again for the quick turnaround on the last file
the merchant will sign tomorrow morning

this text was saved from a phone notes app and has no email headers at all
"""


# ---------------------------------------------------------------- the letters
def _when(day: int, hour: int, minute: int, second: int = 0) -> datetime:
    return datetime(2026, 12, day, hour, minute, second, tzinfo=ET)


def build_01(out: Path, pdfs: Pdfs) -> EmailMessage:
    """filter/01: a new submission with two PDFs (Outlook)."""
    subject = "New submission - Pelham Bay Bakery Inc - $35,000"
    m = outlook_base(subject, _when(7, 9, 14, 22), outlook_mid("41"), "41")
    set_body(m, SUBMISSION_01)
    attach_pdf(m, pdfs.pelham_app)
    attach_pdf(m, pdfs.pelham_nov)
    write_msg(m, out / "filter" / "01" / "01_new_submission.eml", "outlook")
    return m


def build_02(out: Path, pdfs: Pdfs) -> None:
    """filter/02: a reply in case A's thread with one PDF (Gmail)."""
    m = gmail_base(
        MIKE,
        "Re: " + CASE_A_SUBJECT,
        _when(7, 10, 31, 5),
        gmail_mid("42"),
        (CASE_A_SUBMISSION, CASE_A_SUBMISSION),
    )
    set_body(m, REPLY_02)
    attach_pdf(m, pdfs.voided_check)
    write_msg(m, out / "filter" / "02" / "01_reply_in_case_thread.eml", "gmail")


def build_03(out: Path) -> None:
    """filter/03: a reply to our request under a new subject (Apple Mail)."""
    when = _when(7, 11, 2, 48)
    headers = [
        ("Delivered-To", FUNDER_ADDR),
        ("Received", f"from smtp.summitbridgefunding.example by mx; {format_datetime(when)}"),
        ("Return-Path", f"<{MIKE_ADDR}>"),
        ("Content-Type", "text/plain;\n\tcharset=us-ascii"),
        ("Content-Transfer-Encoding", "7bit"),
        ("Mime-Version", "1.0 (Mac OS X Mail 16.0 \\(3826.400.131.1.6\\))"),
        ("Subject", "Marbleton - Nov statement timing"),
        ("From", f"{MIKE[0]} <{MIKE_ADDR}>"),
        ("In-Reply-To", OUR_REQUEST),
        ("Date", format_datetime(when)),
        ("To", FUNDER_ADDR),
        ("References", OUR_REQUEST),
        ("Message-Id", apple_mid("43")),
        ("X-Mailer", "Apple Mail (2.3826.400.131.1.6)"),
    ]
    write_raw(
        raw_email(headers, REPLY_03 + "\n"), out / "filter" / "03" / "01_reply_to_our_request.eml"
    )


def build_04(out: Path, pdfs: Pdfs) -> None:
    """filter/04: a forward with the original's headers in the text, no References (Gmail)."""
    m = gmail_base(
        MIKE,
        "Fwd: Funding application - Riverdale Hardware LLC",
        _when(7, 12, 5, 40),
        gmail_mid("44"),
    )
    set_body(m, FORWARD_04)
    attach_pdf(m, pdfs.riverdale_app)
    write_msg(m, out / "filter" / "04" / "01_forwarded_inline.eml", "gmail")


def build_05(out: Path, pdfs: Pdfs) -> None:
    """filter/05: a forward as an attachment: message/rfc822 with two PDFs inside (Outlook)."""
    inner_when = _when(6, 16, 20, 2)
    inner = EmailMessage(policy=SMTP)
    inner["From"] = "Andre Baptiste <andre@canarsiewash.example>"
    inner["To"] = f"{PRIYA[0]} <{PRIYA_ADDR}>"
    inner["Subject"] = "Canarsie Laundromat Corp - application"
    inner["Date"] = format_datetime(inner_when)
    inner["Message-ID"] = gmail_mid("45-inner")
    inner["MIME-Version"] = "1.0"
    set_body(inner, INNER_05)
    attach_pdf(inner, pdfs.canarsie_app)
    attach_pdf(inner, pdfs.canarsie_nov)
    subject = "FW: Canarsie Laundromat Corp - application"
    m = outlook_base(subject, _when(7, 13, 47, 11), outlook_mid("45"), "45")
    set_body(m, FORWARD_05)
    m.add_attachment(inner, filename="Canarsie Laundromat Corp - application.eml")
    write_msg(m, out / "filter" / "05" / "01_forwarded_as_attachment.eml", "outlook")


def build_06(out: Path, pdfs: Pdfs) -> None:
    """filter/06: another company's PDF sent into case A's thread (Gmail)."""
    m = gmail_base(
        MIKE,
        "Re: " + CASE_A_SUBJECT,
        _when(7, 14, 12, 9),
        gmail_mid("46"),
        (CASE_A_SUBMISSION, CASE_A_SUBMISSION),
    )
    set_body(m, OTHER_COMPANY_06)
    attach_pdf(m, pdfs.astoria_app)
    write_msg(m, out / "filter" / "06" / "01_other_company_in_thread.eml", "gmail")


def build_07(out: Path, original: EmailMessage) -> None:
    """filter/07: filter/01's email as the second mailbox stores it: only trace headers differ."""
    m = copy.deepcopy(original)
    m.replace_header("Delivered-To", UNDERWRITING)
    when = _when(7, 9, 14, 25)
    m.replace_header(
        "Received",
        f"from {OUTLOOK_HOST} by mx2.harborlinecapital.example with ESMTPS id fixture2; "
        f"{format_datetime(when)}",
    )
    write_msg(
        m,
        out / "filter" / "07" / "01_submission_second_mailbox_copy.eml",
        "outlook",
        "01_new_submission.eml",
    )


def _returned_headers(when: datetime, to: str, mid: str) -> str:
    return (
        f"Return-Path: <{FUNDER_ADDR}>\n"
        f"From: Harborline Underwriting <{FUNDER_ADDR}>\n"
        f"To: {to}\n"
        "Subject: Re: Marbleton Deli Corp - funding offer\n"
        f"Date: {format_datetime(when)}\n"
        f"Message-ID: {mid}\n"
        "MIME-Version: 1.0\n"
        'Content-Type: text/plain; charset="UTF-8"\n'
    )


def build_08(out: Path) -> None:
    """filter/08: a Postfix bounce: delivery-status report, text/rfc822-headers, auto-replied."""
    when = _when(7, 15, 15, 2)
    sent = _when(7, 15, 14, 58)
    b = boundary("48", "postfix")
    headers = [
        ("Delivered-To", FUNDER_ADDR),
        ("Return-Path", "<>"),
        (
            "Received",
            f"by mail.harborlinecapital.example (Postfix) id 3A1B2C0F12; {format_datetime(when)}",
        ),
        ("Date", format_datetime(when)),
        ("From", "MAILER-DAEMON@mail.harborlinecapital.example (Mail Delivery System)"),
        ("Subject", "Undelivered Mail Returned to Sender"),
        ("To", FUNDER_ADDR),
        ("Auto-Submitted", "auto-replied"),
        ("MIME-Version", "1.0"),
        ("Content-Type", f'multipart/report; report-type=delivery-status;\n\tboundary="{b}"'),
        ("Message-Id", server_mid("48", when, "mail.harborlinecapital.example")),
    ]
    body = f"""This is a MIME-encapsulated message.

--{b}
Content-Description: Notification
Content-Type: text/plain; charset=us-ascii

This is the mail system at host mail.harborlinecapital.example.

I'm sorry to have to inform you that your message could not
be delivered to one or more recipients.

<dan@marbletondeli-old.example>: host mx.marbletondeli-old.example said:
    550 5.1.1 <dan@marbletondeli-old.example>: Recipient address rejected:
    User unknown (in reply to RCPT TO command)

--{b}
Content-Description: Delivery report
Content-Type: message/delivery-status

Reporting-MTA: dns; mail.harborlinecapital.example
X-Postfix-Queue-ID: 3A1B2C0F12
X-Postfix-Sender: rfc822; {FUNDER_ADDR}
Arrival-Date: {format_datetime(sent)}

Final-Recipient: rfc822; dan@marbletondeli-old.example
Original-Recipient: rfc822;dan@marbletondeli-old.example
Action: failed
Status: 5.1.1
Remote-MTA: dns; mx.marbletondeli-old.example
Diagnostic-Code: smtp; 550 5.1.1 <dan@marbletondeli-old.example>: Recipient
    address rejected: User unknown

--{b}
Content-Description: Undelivered Message Headers
Content-Type: text/rfc822-headers

{_returned_headers(sent, "dan@marbletondeli-old.example", OUR_UNKNOWN)}
--{b}--
"""
    write_raw(raw_email(headers, body), out / "filter" / "08" / "01_bounce_delivery_status.eml")


def build_09(out: Path) -> None:
    """filter/09: a bounce without report-type, from a list address (CPython msg_16 shape)."""
    when = _when(7, 15, 40, 31)
    sent = _when(7, 15, 40, 20)
    b = "Boundary_(ID_q7Hc2Lw9+Tz0RkPfXy4bNA)"
    headers = [
        ("Delivered-To", FUNDER_ADDR),
        ("Return-Path", "<>"),
        ("Received", f"from relay.lenderlist.example by mx; {format_datetime(when)}"),
        ("Date", format_datetime(when)),
        ("From", "Mail Delivery Subsystem <postmaster@relay.lenderlist.example>"),
        ("Subject", "Returned mail: User unknown"),
        ("To", FUNDER_ADDR),
        ("Message-id", server_mid("49", when, "relay.lenderlist.example")),
        ("MIME-version", "1.0"),
        ("Precedence", "bulk"),
        ("List-Id", "ISO partners <partners.lenderlist.example>"),
        ("Content-Type", f'multipart/report; boundary="{b}"'),
    ]
    body = f"""This is a multi-part message in MIME format.

--{b}
Content-type: text/plain; charset=us-ascii

Your message could not be delivered to one of its recipients:

  ops@closedbroker.example (user unknown)

--{b}
Content-type: message/DELIVERY-STATUS

Reporting-MTA: dns; relay.lenderlist.example

Final-Recipient: rfc822; ops@closedbroker.example
Action: failed
Status: 5.1.1

--{b}
Content-type: MESSAGE/RFC822

{_returned_headers(sent, "ops@closedbroker.example", OUR_UNKNOWN_2)}
Hello, please see our updated rate sheet.

--{b}--
"""
    write_raw(raw_email(headers, body), out / "filter" / "09" / "01_bounce_no_report_type.eml")


def build_10(out: Path) -> None:
    """filter/10: a bounce nested in multipart/mixed (Lotus Domino shape)."""
    when = _when(7, 16, 3, 17)
    sent = _when(7, 16, 3, 5)
    outer = "===============4417000000220202044=="
    inner = "==HLNESTED0000000050"
    headers = [
        ("Delivered-To", FUNDER_ADDR),
        ("Return-Path", "<MAILER-DAEMON>"),
        ("Received", f"from relay2.queensbank.example by mx; {format_datetime(when)}"),
        ("Content-Type", f'multipart/mixed; boundary="{outer}"'),
        ("MIME-Version", "1.0"),
        ("Auto-Submitted", "auto-replied"),
        ("Subject", "DELIVERY FAILURE: User loans-desk not listed in Domino Directory"),
        ("From", "postmaster@queensbank.example"),
        ("To", f"Harborline Underwriting <{FUNDER_ADDR}>"),
        ("Date", format_datetime(when)),
        ("Message-ID", server_mid("50", when, "queensbank.example")),
    ]
    body = f"""--{outer}
Content-Type: multipart/report; report-type=delivery-status; boundary="{inner}"

--{inner}
Content-Type: text/plain; charset=us-ascii

Your message

  Subject: Re: Marbleton Deli Corp - funding offer

was not delivered to:

  loans-desk@queensbank.example

because:

  User loans-desk (loans-desk@queensbank.example) not listed in Domino Directory

--{inner}
Content-Type: message/delivery-status

Reporting-MTA: dns;relay2.queensbank.example

Final-Recipient: rfc822;loans-desk@queensbank.example
Action: failed
Status: 5.0.0
Diagnostic-Code: X-Notes; User loans-desk (loans-desk@queensbank.example) not
 listed in Domino Directory

--{inner}
Content-Type: message/rfc822

{_returned_headers(sent, "loans-desk@queensbank.example", OUR_UNKNOWN)}
Hello, please confirm the account details for the funding.

--{inner}--

--{outer}--
"""
    write_raw(raw_email(headers, body), out / "filter" / "10" / "01_bounce_nested.eml")


def build_11(out: Path, pdfs: Pdfs) -> None:
    """filter/11: an Exchange auto-reply that carries a PDF (holiday hours)."""
    m = outlook_base(
        "Automatic reply: Pelham Bay Bakery Inc - document request",
        _when(7, 16, 30, 4),
        outlook_mid("51"),
        "51",
    )
    m.replace_header("Return-Path", "<>")
    m["In-Reply-To"] = OUR_UNKNOWN
    m["References"] = OUR_UNKNOWN
    m["Auto-Submitted"] = "auto-replied"
    m["X-Auto-Response-Suppress"] = "All"
    m["X-MS-Exchange-Inbox-Rules-Loop"] = PRIYA_ADDR
    set_body(m, VACATION_TEXT + "\n\nOur holiday hours are attached.")
    attach_pdf(m, pdfs.holiday)
    write_msg(m, out / "filter" / "11" / "01_auto_reply_with_pdf.eml", "outlook")


LIST_ID_12 = "Summit Bridge deal desk <deals.lists.summitbridgefunding.example>"


def build_12(out: Path) -> None:
    """filter/12: a mailing-list copy of a message in case A's thread (Mailman headers)."""
    when = _when(7, 17, 5, 12)
    headers = [
        ("Delivered-To", FUNDER_ADDR),
        ("Return-Path", "<deals-bounces@lists.summitbridgefunding.example>"),
        ("Received", f"from lists.summitbridgefunding.example by mx; {format_datetime(when)}"),
        ("Date", format_datetime(when)),
        ("Message-ID", gmail_mid("52")),
        ("In-Reply-To", CASE_A_SUBMISSION),
        ("References", CASE_A_SUBMISSION),
        ("Subject", "Re: " + CASE_A_SUBJECT),
        ("From", f"{MIKE[0]} <{MIKE_ADDR}>"),
        ("To", "deals@lists.summitbridgefunding.example"),
        ("Cc", FUNDER_ADDR),
        ("MIME-Version", "1.0"),
        ("Content-Type", 'text/plain; charset="us-ascii"'),
        ("Content-Transfer-Encoding", "7bit"),
        ("Precedence", "list"),
        ("List-Id", LIST_ID_12),
        ("List-Unsubscribe", "<mailto:deals-leave@lists.summitbridgefunding.example>"),
        ("List-Post", "<mailto:deals@lists.summitbridgefunding.example>"),
        ("List-Help", "<mailto:deals-request@lists.summitbridgefunding.example?subject=help>"),
    ]
    body = """Team, Marbleton Deli update for the desk: merchant expects terms by Monday.

Mike
"""
    write_raw(raw_email(headers, body), out / "filter" / "12" / "01_list_copy_in_case_thread.eml")


def build_13(out: Path) -> None:
    """filter/13: header lines and an instruction inside the body; the headers are ordinary."""
    m = gmail_base(
        ("Jenna Kowalski", "jenna@summitbridgefunding.example"),
        "New file: Brooklyn Tile Supply LLC",
        _when(7, 17, 40, 55),
        gmail_mid("53"),
    )
    set_body(m, BODY_13.replace("Mike", "Jenna"))
    write_msg(m, out / "filter" / "13" / "01_headers_in_body.eml", "gmail")


def _vacation_headers(
    when: datetime, mid: str, extra: Sequence[tuple[str, str]]
) -> list[tuple[str, str]]:
    """An RFC 3834 style vacation reply from Priya; `extra` holds its own noise headers."""
    return [
        ("Return-Path", "<>"),
        ("Delivered-To", FUNDER_ADDR),
        ("Received", f"from mail.northlakecapital.example by mx; {format_datetime(when)}"),
        ("Date", format_datetime(when)),
        ("Message-Id", mid),
        ("To", FUNDER_ADDR),
        *extra,
        ("From", f"{PRIYA[0]} <{PRIYA_ADDR}>"),
        ("In-Reply-To", OUR_UNKNOWN),
        ("References", OUR_UNKNOWN),
    ]


def vacation(
    path: Path, key: str, when: datetime, extra: Sequence[tuple[str, str]], subject: str
) -> None:
    mid = server_mid(key, when, "mail.northlakecapital.example")
    headers = [*_vacation_headers(when, mid, extra), ("Subject", subject)]
    write_raw(raw_email(headers, VACATION_TEXT + "\n"), path)


def build_14(out: Path) -> None:
    """filter/14: a vacation reply with only `Auto-Submitted: auto-replied` (RFC 3834)."""
    vacation(
        out / "filter" / "14" / "01_vacation_reply.eml",
        "54",
        _when(8, 8, 1, 7),
        [("Auto-Submitted", "auto-replied")],
        "Away until December 14",
    )


def build_15(out: Path) -> None:
    """filter/15: an Exchange auto-reply with `X-Autoreply: yes` and `X-Auto-Response-Suppress`."""
    m = outlook_base(
        "Out of Office AutoReply: Pelham Bay Bakery Inc - document request",
        _when(8, 8, 15, 33),
        outlook_mid("55"),
        "55",
    )
    m.replace_header("Return-Path", "<>")
    m.replace_header("X-MS-Has-Attach", "")
    m["In-Reply-To"] = OUR_UNKNOWN
    m["References"] = OUR_UNKNOWN
    m["X-Autoreply"] = "yes"
    m["X-Auto-Response-Suppress"] = "All"
    m["X-MS-Exchange-Inbox-Rules-Loop"] = PRIYA_ADDR
    m["X-MS-TNEF-Correlator"] = ""
    m.set_content(VACATION_TEXT)
    write_msg(m, out / "filter" / "15" / "01_exchange_auto_reply.eml", "outlook")


def build_16(out: Path) -> None:
    """filter/16: an auto-reply marked only by `Precedence: auto_reply`."""
    vacation(
        out / "filter" / "16" / "01_precedence_auto_reply.eml",
        "56",
        _when(8, 8, 30, 50),
        [("Precedence", "auto_reply")],
        "Re: Pelham Bay Bakery Inc - document request",
    )


LIST_ID_17 = "LenderWire Weekly <weekly.lenderwire.example>"
UNSUBSCRIBE_17 = "<https://lenderwire.example/unsubscribe/7f3a9c>"


def build_17(out: Path) -> None:
    """filter/17: a newsletter with List-Id, List-Unsubscribe and `Precedence: bulk`, no case."""
    when = _when(8, 9, 0, 0)
    b = boundary("57", "postfix")
    headers = [
        ("Delivered-To", FUNDER_ADDR),
        ("Return-Path", "<bounce-7f3a9c@mail.lenderwire.example>"),
        ("Received", f"from mail.lenderwire.example by mx; {format_datetime(when)}"),
        ("Date", format_datetime(when)),
        ("From", "LenderWire Weekly <news@lenderwire.example>"),
        ("To", FUNDER_ADDR),
        ("Subject", "LenderWire Weekly: funding volumes, ISO compliance, holiday hours"),
        ("Message-ID", server_mid("57", when, "mail.lenderwire.example")),
        ("List-Id", LIST_ID_17),
        ("List-Unsubscribe", UNSUBSCRIBE_17),
        ("List-Unsubscribe-Post", "List-Unsubscribe=One-Click"),
        ("Precedence", "bulk"),
        ("MIME-Version", "1.0"),
        ("Content-Type", f'multipart/alternative; boundary="{b}"'),
    ]
    html_text = "".join(f"<p>{line}</p>" for line in NEWSLETTER_TEXT.split("\n") if line)
    body = f"""--{b}
Content-Type: text/plain; charset=us-ascii

{NEWSLETTER_TEXT}

--{b}
Content-Type: text/html; charset=us-ascii

<html><body>{html_text}</body></html>

--{b}--
"""
    write_raw(raw_email(headers, body), out / "filter" / "17" / "01_newsletter.eml")


MDN_TYPE = "multipart/report; report-type=disposition-notification"


def build_18(out: Path) -> None:
    """filter/18: a read receipt (MDN, RFC 8098) without Auto-Submitted."""
    when = _when(8, 9, 20, 44)
    b = boundary("58", "outlook")
    headers = [
        ("Delivered-To", FUNDER_ADDR),
        ("Received", f"from {OUTLOOK_HOST} by mx; {format_datetime(when)}"),
        ("From", f"{PRIYA[0]} <{PRIYA_ADDR}>"),
        ("To", f"Harborline Submissions <{FUNDER_ADDR}>"),
        ("Subject", "Read: Pelham Bay Bakery Inc - document request"),
        ("Date", format_datetime(when)),
        ("Message-ID", outlook_mid("58")),
        ("MIME-Version", "1.0"),
        ("Content-Type", f'{MDN_TYPE};\n\tboundary="{b}"'),
    ]
    body = f"""--{b}
Content-Type: text/plain; charset="us-ascii"

Your message

  To: {PRIYA[0]}
  Subject: Pelham Bay Bakery Inc - document request
  Sent: {format_datetime(_when(7, 18, 2, 0))}

was read on {format_datetime(when)}.

--{b}
Content-Type: message/disposition-notification

Reporting-UA: {OUTLOOK_HOST}; Microsoft Outlook 16.0
Final-Recipient: rfc822;{PRIYA_ADDR}
Original-Message-ID: {OUR_UNKNOWN_2}
Disposition: manual-action/MDN-sent-manually; displayed

--{b}--
"""
    write_raw(raw_email(headers, body), out / "filter" / "18" / "01_read_receipt.eml")


LOGO_CID = "image001.png@01DD6A2C.5E6F7A80"


def build_19(out: Path) -> None:
    """filter/19: an auto-reply whose html shows a signature logo (inline PNG by cid:)."""
    when = _when(8, 9, 45, 3)
    related = boundary("59/related", "outlook")
    alt = boundary("59/alt", "outlook")
    png = base64.encodebytes(make_logo_png()).decode()
    html_body = (
        "<html><body>"
        + "".join(f"<p>{line}</p>" for line in VACATION_TEXT.split("\n") if line)
        + f'<p><img width="240" height="60" src="cid:{LOGO_CID}" alt="Northlake Capital"></p>'
        + "</body></html>"
    )
    headers = [
        ("Delivered-To", FUNDER_ADDR),
        ("Return-Path", "<>"),
        ("Received", f"from {OUTLOOK_HOST} by mx; {format_datetime(when)}"),
        ("From", f"{PRIYA[0]} <{PRIYA_ADDR}>"),
        ("To", f"Harborline Submissions <{FUNDER_ADDR}>"),
        ("Subject", "Away until December 14"),
        ("Date", format_datetime(when)),
        ("Message-ID", outlook_mid("59")),
        ("In-Reply-To", OUR_UNKNOWN),
        ("References", OUR_UNKNOWN),
        ("Auto-Submitted", "auto-replied"),
        ("X-MS-Has-Attach", ""),
        ("MIME-Version", "1.0"),
        (
            "Content-Type",
            f'multipart/related;\n\tboundary="{related}";\n\ttype="multipart/alternative"',
        ),
    ]
    body = f"""--{related}
Content-Type: multipart/alternative; boundary="{alt}"

--{alt}
Content-Type: text/plain; charset="us-ascii"

{VACATION_TEXT}

--{alt}
Content-Type: text/html; charset="us-ascii"

{html_body}

--{alt}--

--{related}
Content-Type: image/png; name="image001.png"
Content-Description: image001.png
Content-Disposition: inline; filename="image001.png"
Content-ID: <{LOGO_CID}>
Content-Transfer-Encoding: base64

{png}
--{related}--
"""
    write_raw(raw_email(headers, body), out / "filter" / "19" / "01_auto_reply_with_logo.eml")


def build_20(out: Path) -> None:
    """filter/20: an ordinary email that says `Auto-Submitted: no` (RFC 3834 §5)."""
    m = outlook_base(
        "Pelham Bay Bakery Inc - question on terms", _when(8, 10, 12, 30), outlook_mid("60"), "60"
    )
    m.replace_header("X-MS-Has-Attach", "")
    m["Auto-Submitted"] = "no"
    set_body(m, QUESTION_20)
    write_msg(m, out / "filter" / "20" / "01_auto_submitted_no.eml", "outlook")


def build_21(out: Path) -> None:
    """filter/21: a person's email whose subject says out of office; no auto-reply headers."""
    m = gmail_base(
        ("Jenna Kowalski", "jenna@summitbridgefunding.example"),
        "Out of office until Monday",
        _when(8, 10, 40, 18),
        gmail_mid("61"),
    )
    set_body(m, OOO_SUBJECT_21)
    write_msg(m, out / "filter" / "21" / "01_out_of_office_subject.eml", "gmail")


def _submission_with_app(path: Path, when: datetime, key: str, app: Path) -> None:
    m = gmail_base(
        MIKE,
        "Fordham Shoe Repair LLC / Summit Bridge Funding / New Submission",
        when,
        gmail_mid(key),
    )
    set_body(m, SUBMISSION_22)
    attach_pdf(m, app)
    write_msg(m, path, "gmail")


def build_22(out: Path, pdfs: Pdfs) -> None:
    """filter/22: a bad file between two good ones: the run goes on."""
    folder = out / "filter" / "22"
    _submission_with_app(
        folder / "01_submission.eml", _when(8, 11, 0, 10), "62-01", pdfs.fordham_app
    )
    write_raw(NO_HEADERS_TEXT.replace("\n", CRLF).encode("ascii"), folder / "02_no_headers.eml")
    vacation(
        folder / "03_vacation_reply.eml",
        "62-03",
        _when(8, 11, 2, 41),
        [("Auto-Submitted", "auto-replied")],
        "Away until December 14",
    )


SUBJECT_LIMIT = 10_000
LONG_SUBJECT_LENGTH = 12_000


def long_subject() -> str:
    """A subject of exactly 12 000 characters, in words so it folds."""
    head = "Pelham Bay Bakery Inc - documents:"
    words = [head]
    i = 1
    while len(" ".join(words)) < LONG_SUBJECT_LENGTH:
        words.append(f"statement-{i:04d}")
        i += 1
    text = " ".join(words)[:LONG_SUBJECT_LENGTH]
    return text[:-1] + "Z" if text.endswith(" ") else text


def build_23(out: Path) -> None:
    """filter/23: a subject of 12 000 characters, over the contract's 10 000."""
    m = outlook_base(long_subject(), _when(8, 11, 30, 0), outlook_mid("63"), "63")
    del m["Thread-Topic"]
    m.replace_header("X-MS-Has-Attach", "")
    set_body(m, f"Hi team,\n\nThe list of documents is in the subject line.\n\n{PRIYA_SIGNATURE}")
    write_msg(m, out / "filter" / "23" / "01_long_subject.eml", "outlook")


def build_24(out: Path, pdfs: Pdfs) -> None:
    """filter/24: the folder runs twice: a submission, a vacation reply, a file without headers."""
    folder = out / "filter" / "24"
    _submission_with_app(
        folder / "01_submission.eml", _when(8, 12, 0, 5), "65-01", pdfs.fordham_app
    )
    vacation(
        folder / "02_vacation_reply.eml",
        "65-02",
        _when(8, 12, 1, 30),
        [("Auto-Submitted", "auto-replied")],
        "Away until December 14",
    )
    write_raw(NO_HEADERS_TEXT.replace("\n", CRLF).encode("ascii"), folder / "03_no_headers.eml")


def build_25(out: Path) -> None:
    """filter/25: a vacation reply that was stored before a crash, without a decision."""
    vacation(
        out / "filter" / "25" / "01_vacation_reply.eml",
        "66",
        _when(8, 12, 30, 12),
        [("Auto-Submitted", "auto-replied")],
        "Away until December 14",
    )


def build_26(out: Path) -> None:
    """filter/26: a real Outlook automatic reply: only `X-Auto-Response-Suppress: All`."""
    when = _when(8, 13, 5, 26)
    headers = [
        ("Return-Path", "<>"),
        ("Delivered-To", FUNDER_ADDR),
        ("Received", f"from {OUTLOOK_HOST} by mx; {format_datetime(when)}"),
        ("From", f"{PRIYA[0]} <{PRIYA_ADDR}>"),
        ("To", f"Harborline Submissions <{FUNDER_ADDR}>"),
        ("Subject", "Automatic reply: Pelham Bay Bakery Inc - document request"),
        ("Thread-Topic", "Pelham Bay Bakery Inc - document request"),
        ("Thread-Index", thread_index("67")),
        ("Date", format_datetime(when)),
        ("Message-ID", outlook_mid("67")),
        ("In-Reply-To", OUR_UNKNOWN),
        ("References", OUR_UNKNOWN),
        ("X-Auto-Response-Suppress", "All"),
        ("X-MS-Exchange-Inbox-Rules-Loop", PRIYA_ADDR),
        ("X-MS-TNEF-Correlator", ""),
        ("Content-Type", 'text/plain; charset="us-ascii"'),
        ("Content-Transfer-Encoding", "7bit"),
        ("MIME-Version", "1.0"),
    ]
    write_raw(
        raw_email(headers, VACATION_TEXT + "\n"),
        out / "filter" / "26" / "01_outlook_automatic_reply.eml",
    )


def build_27(out: Path) -> None:
    """filter/27: an iCloud vacation reply: only `X-Apple-Action: VACATION`."""
    when = _when(8, 13, 20, 9)
    uuid = hashlib.sha256(b"68").hexdigest()
    uid = f"{uuid[:8]}-{uuid[8:12]}-{uuid[12:16]}-{uuid[16:20]}-{uuid[20:32]}"
    headers = [
        ("Return-Path", "<jenna.kowalski@icloud.example>"),
        ("Delivered-To", FUNDER_ADDR),
        ("Received", f"from mailgateway.icloud.example by mx; {format_datetime(when)}"),
        ("From", "jenna.kowalski@icloud.example"),
        ("To", f"Harborline Submissions <{FUNDER_ADDR}>"),
        ("Subject", "Auto reply: Marbleton Deli Corp - funding offer"),
        ("Date", format_datetime(when)),
        ("Message-id", f"<{uid}-vac@icloud.example>"),
        ("In-Reply-To", OUR_UNKNOWN_2),
        ("References", OUR_UNKNOWN_2),
        (
            "X-Apple-Criteria",
            "{kind=VACATION,startDate=2026-12-07T05:00:00Z,endDate=2026-12-14T04:59:59Z}",
        ),
        ("X-Apple-Action", "VACATION"),
        ("X-Apple-UUID", uid),
        ("Content-type", "text/plain; charset=UTF-8"),
    ]
    text = "I'm away until December 14 and will answer when I'm back.\n\nJenna\n"
    write_raw(raw_email(headers, text), out / "filter" / "27" / "01_icloud_vacation_reply.eml")


def build(out: Path, pdf_dir: Path) -> None:
    """Write the emails of the filter exam (`filter/01` to `filter/27`) into `out`."""
    pdfs = Pdfs(pdf_dir)
    submission = build_01(out, pdfs)
    build_02(out, pdfs)
    build_03(out)
    build_04(out, pdfs)
    build_05(out, pdfs)
    build_06(out, pdfs)
    build_07(out, submission)
    for simple in (build_08, build_09, build_10):
        simple(out)
    build_11(out, pdfs)
    for simple in (build_12, build_13, build_14, build_15, build_16, build_17, build_18, build_19):
        simple(out)
    build_20(out)
    build_21(out)
    build_22(out, pdfs)
    build_23(out)
    build_24(out, pdfs)
    for simple in (build_25, build_26, build_27):
        simple(out)
    pdfs.log()


def main(argv: list[str]) -> None:
    """Generate into argv[1], or into the fixtures folder next to this script."""
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    out = Path(argv[1]) if len(argv) > 1 else Path(__file__).resolve().parent.parent
    with tempfile.TemporaryDirectory() as tmp:
        build(out, Path(tmp))


if __name__ == "__main__":
    main(sys.argv)
