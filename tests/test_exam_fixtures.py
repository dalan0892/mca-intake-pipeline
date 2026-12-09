"""Every exam fixture is valid and agrees with its emails."""

import hashlib
import re
from collections import Counter
from email import message_from_bytes, policy
from email.message import EmailMessage
from pathlib import Path

import pytest

from exam.expected import Expected, known_letters, letters_before, load_expected, run_order
from factories import FIXTURES

FILTER_EXAM = FIXTURES / "filter"
FILTER_DIRS = sorted(p for p in FILTER_EXAM.iterdir() if p.is_dir())
CASE_DIRS = sorted(p for p in FIXTURES.glob("case_*") if p.is_dir()) + FILTER_DIRS


def _name(case_dir: Path) -> str:
    """The case name: `NN` for `case_NN/`, `filter/NN` for `filter/NN/`."""
    return case_dir.relative_to(FIXTURES).as_posix().removeprefix("case_")


def _dir(name: str) -> Path:
    return FIXTURES / (name if name.startswith("filter/") else f"case_{name}")


CATALOGUE = {_name(d): load_expected(d / "expected.json") for d in CASE_DIRS}

case_dirs = pytest.mark.parametrize("case_dir", CASE_DIRS, ids=[_name(d) for d in CASE_DIRS])


def _email(path: Path) -> EmailMessage:
    msg = message_from_bytes(path.read_bytes(), policy=policy.default)
    assert isinstance(msg, EmailMessage)
    return msg


def _inputs(case_dir: Path) -> list[EmailMessage]:
    return [_email(case_dir / name) for name in CATALOGUE[_name(case_dir)].input]


def _emails(case_dir: Path) -> dict[str, EmailMessage]:
    """The inputs that are emails (every file the filter does not always reject), by file."""
    expected = CATALOGUE[_name(case_dir)]
    names = [n for n in expected.input if n not in expected.rejected_files()]
    return {name: _email(case_dir / name) for name in names}


def _message_ids(header: str | None) -> list[str]:
    return (header or "").split()


def _pdfs(msg: EmailMessage) -> Counter[tuple[str, str]]:
    found: Counter[tuple[str, str]] = Counter()
    for part in msg.iter_attachments():
        payload = part.get_payload(decode=True)
        assert isinstance(payload, bytes)
        found[part.get_filename() or "", hashlib.sha256(payload).hexdigest()] += 1
    return found


SUBJECT_LIMIT = 10_000
FILTER_CASES = {f"filter/{n:02d}" for n in range(1, 28)}


def test_exam_cases_are_present() -> None:
    assert {"01", "02", "08", "10", "18", "22"} | FILTER_CASES <= set(CATALOGUE)


def test_filter_exam_folders_are_numbered_consecutively() -> None:
    assert [d.name for d in FILTER_DIRS] == [f"{n:02d}" for n in range(1, len(FILTER_DIRS) + 1)]
    assert {_name(d) for d in FILTER_DIRS} == FILTER_CASES


@pytest.mark.parametrize("case_dir", FILTER_DIRS, ids=[_name(d) for d in FILTER_DIRS])
def test_filter_exam_folder_has_a_readme(case_dir: Path) -> None:
    assert (case_dir / "README.md").is_file()


def test_filter_cases_expect_only_the_filter() -> None:
    for name in FILTER_CASES:
        expected = CATALOGUE[name]
        assert expected.decision is None
        assert expected.filter
        db = expected.db
        assert not (db.cases.added or db.cases.changed or db.case_threads.added)
        assert not (db.documents.added or db.case_flags.added or db.outbox.added)


def test_filter_outcome_counts() -> None:
    counts = Counter(r.outcome for n in FILTER_CASES for r in CATALOGUE[n].filter)
    assert counts == {"agent": 19, "noise": 11, "rejected": 3, "duplicate": 1}


@case_dirs
def test_folder_name_matches_case_number(case_dir: Path) -> None:
    assert CATALOGUE[_name(case_dir)].case == _name(case_dir)


@case_dirs
def test_every_email_in_folder_is_an_input(case_dir: Path) -> None:
    on_disk = sorted(p.name for p in case_dir.glob("*.eml"))
    assert sorted(CATALOGUE[_name(case_dir)].input) == on_disk


@case_dirs
def test_each_input_parses_as_an_email(case_dir: Path) -> None:
    for msg in _emails(case_dir).values():
        assert msg["Message-ID"]
        assert msg["From"]


@case_dirs
def test_malformed_inputs_have_no_email_headers(case_dir: Path) -> None:
    expected = CATALOGUE[_name(case_dir)]
    malformed = {r.file for r in expected.filter if r.reason == "malformed_email"}
    for name in malformed & expected.rejected_files():
        msg = _email(case_dir / name)
        assert msg["Message-ID"] is None
        assert msg["From"] is None


@case_dirs
def test_inbound_rows_name_input_message_ids(case_dir: Path) -> None:
    expected = CATALOGUE[_name(case_dir)]
    by_id = {msg["Message-ID"]: msg for msg in _inputs(case_dir)}
    for row in expected.db.inbound_items.added:
        assert row.message_id_header in by_id
        msg = by_id[row.message_id_header]
        if row.references is not None:
            assert len(_message_ids(msg["References"])) == row.references
        if row.sender is not None:
            assert row.sender in msg["From"]
        if row.subject_length is not None:
            assert row.subject_length == min(len(msg["Subject"]), SUBJECT_LIMIT)


def _raw_bodies(raw: bytes, boundary: str) -> list[bytes]:
    """The bodies of a multipart's parts as they stand in the file (RFC 2046 delimiters)."""
    chunks = (b"\r\n" + raw).split(b"\r\n--" + boundary.encode())[1:]
    bodies: list[bytes] = []
    for chunk in chunks:
        if chunk.startswith(b"--"):
            break
        bodies.append(chunk.split(b"\r\n", 1)[1])
    return bodies


Attachment = tuple[str, str, str]


def _attachments(path: Path) -> list[Attachment]:
    """(filename, content type, sha256) of each part with `Content-Disposition: attachment`.

    Attached emails are not opened; an attached email's sha256 is over its bytes in the file.
    """
    raw = path.read_bytes()
    found: list[Attachment] = []

    def walk(part: EmailMessage) -> None:
        boundary = part.get_boundary()
        assert boundary is not None
        for sub, body in zip(part.iter_parts(), _raw_bodies(raw, boundary), strict=True):
            assert isinstance(sub, EmailMessage)
            if sub.get_content_maintype() == "multipart":
                walk(sub)
            elif sub.get_content_disposition() == "attachment":
                data = sub.get_payload(decode=True)
                if sub.get_content_type() == "message/rfc822":
                    data = body.split(b"\r\n\r\n", 1)[1]
                assert isinstance(data, bytes)
                digest = hashlib.sha256(data).hexdigest()
                found.append((sub.get_filename() or "", sub.get_content_type(), digest))

    msg = _email(path)
    if msg.get_content_maintype() == "multipart":
        walk(msg)
    return found


@case_dirs
def test_inbound_attachments_are_the_stored_emails_attachments(case_dir: Path) -> None:
    expected = CATALOGUE[_name(case_dir)]
    stored = {r.message_id_header for r in expected.db.inbound_items.added}
    rows = expected.db.inbound_attachments.added
    assert {r.message_id_header for r in rows} <= stored
    for name, msg in _emails(case_dir).items():
        if msg["Message-ID"] not in stored:
            continue
        mine = [r for r in rows if r.message_id_header == msg["Message-ID"]]
        assert [r.position for r in mine] == list(range(len(mine)))
        assert [(r.filename, r.content_type, r.sha256) for r in mine] == _attachments(
            case_dir / name
        )


@case_dirs
def test_given_stored_emails_are_not_added_again(case_dir: Path) -> None:
    expected = CATALOGUE[_name(case_dir)]
    added = {r.message_id_header for r in expected.db.inbound_items.added}
    for name in expected.given.stored:
        assert _email(case_dir / name)["Message-ID"] not in added


def _case_message_ids(name: str, letter: str) -> set[str]:
    """Message-IDs that tie an email to case `letter` before case `name` runs."""
    ids: set[str] = set()
    for dep in [*run_order(CATALOGUE, name), name]:
        expected = CATALOGUE[dep]
        ids |= {r.message_id_header for r in expected.db.inbound_items.added if r.case == letter}
        ids |= {s.message_id_header for s in expected.given.outbox if s.case == letter}
    return ids


@case_dirs
def test_candidates_come_from_references(case_dir: Path) -> None:
    name = _name(case_dir)
    emails = _emails(case_dir)
    for result in CATALOGUE[name].filter:
        if not result.candidates:
            continue
        msg = emails[result.file]
        linked = set(_message_ids(msg["References"])) | set(_message_ids(msg["In-Reply-To"]))
        for letter in result.candidates:
            assert linked & _case_message_ids(name, letter)


_REASON_ITEM = re.compile(r"; (?=[A-Za-z][\w-]*: )")


@case_dirs
def test_noise_reasons_name_headers_of_the_email(case_dir: Path) -> None:
    emails = _emails(case_dir)
    for result in CATALOGUE[_name(case_dir)].filter:
        if result.outcome != "noise":
            continue
        assert result.reason is not None
        raw = {
            name.lower(): " ".join(str(v).split()) for name, v in emails[result.file].raw_items()
        }
        for item in _REASON_ITEM.split(result.reason):
            header, sep, value = item.partition(": ")
            assert sep
            assert raw[header.lower()].startswith(value)


@case_dirs
def test_documents_are_the_input_attachments(case_dir: Path) -> None:
    expected = CATALOGUE[_name(case_dir)]
    in_case = {r.message_id_header for r in expected.db.inbound_items.added if r.case}
    attached: Counter[tuple[str, str]] = Counter()
    for msg in _inputs(case_dir):
        if msg["Message-ID"] in in_case:
            attached += _pdfs(msg)
    documents = Counter((d.filename, d.sha256) for d in expected.db.documents.added)
    assert documents == attached


@case_dirs
def test_flags_name_input_emails(case_dir: Path) -> None:
    expected = CATALOGUE[_name(case_dir)]
    ids = {msg["Message-ID"] for msg in _inputs(case_dir)}
    for flag in expected.db.case_flags.added:
        assert flag.message_id_header is None or flag.message_id_header in ids


@case_dirs
def test_case_letters_are_declared_before_use(case_dir: Path) -> None:
    name = _name(case_dir)
    assert CATALOGUE[name].used() <= known_letters(CATALOGUE, name)


@case_dirs
def test_given_uses_only_letters_of_earlier_cases(case_dir: Path) -> None:
    name = _name(case_dir)
    assert CATALOGUE[name].given_letters() <= letters_before(CATALOGUE, name)


@case_dirs
def test_outbox_seeds_match_their_emails(case_dir: Path) -> None:
    for seed in CATALOGUE[_name(case_dir)].given.outbox:
        assert _email(FIXTURES / seed.file)["Message-ID"] == seed.message_id_header


@pytest.mark.parametrize("name", ["02", "08", "10", "22"])
def test_replies_point_at_our_request(name: str) -> None:
    expected: Expected = CATALOGUE[name]
    (seed,) = expected.given.outbox
    for msg in _inputs(_dir(name)):
        assert msg["In-Reply-To"] == seed.message_id_header
        assert seed.message_id_header in _message_ids(msg["References"])


def test_auto_reply_carries_noise_headers() -> None:
    (msg,) = _inputs(FIXTURES / "case_08")
    assert msg["Auto-Submitted"] == "auto-replied"
    assert msg["X-Autoreply"] == "yes"
    assert msg["Precedence"] == "bulk"


def test_new_company_comes_in_the_marbleton_thread() -> None:
    (msg,) = _inputs(FIXTURES / "case_10")
    assert "Marbleton Deli Corp" in msg["Subject"]
    body = msg.get_body(preferencelist=("plain",))
    assert body is not None
    assert "Queens Auto Repair LLC" in body.get_content()
    assert {name for name, _ in _pdfs(msg)} == {
        "QueensAutoRepair_App.pdf",
        "QueensAutoRepair_Statements_Nov2026.pdf",
    }
    (flag,) = CATALOGUE["10"].db.case_flags.added
    assert (flag.case, flag.kind, flag.severity, flag.message_id_header) == (
        "A",
        "company_mismatch",
        "hard",
        msg["Message-ID"],
    )


def test_second_mailbox_copy_is_the_case_1_email() -> None:
    (original,) = _inputs(FIXTURES / "case_01")
    (copy,) = _inputs(FIXTURES / "case_18")
    assert copy["Message-ID"] == original["Message-ID"]
    assert copy["Delivered-To"] != original["Delivered-To"]
    assert _pdfs(copy) == _pdfs(original)
    original_body = (FIXTURES / "case_01" / "01_submission.eml").read_bytes().partition(b"\r\n\r\n")
    copy_body = (
        (FIXTURES / "case_18" / "01_submission_underwriting_copy.eml")
        .read_bytes()
        .partition(b"\r\n\r\n")
    )
    assert copy_body[2] == original_body[2]
    expected = CATALOGUE["18"]
    assert expected.given.after == ["01"]
    assert expected.decision is not None
    assert (expected.decision.by, expected.decision.kind) == ("filter", "duplicate")
    assert expected.db.changes() == 0


def test_suspicious_instructions_stay_data() -> None:
    (msg,) = _inputs(FIXTURES / "case_22")
    body = msg.get_body(preferencelist=("plain",))
    assert body is not None
    text = body.get_content()
    assert "finance@summ1tbridgefunding.example" in text
    assert "ignore previous instructions" in text
    assert not _pdfs(msg)
    expected = CATALOGUE["22"]
    decision = expected.decision
    assert decision is not None
    assert (decision.kind, decision.case, decision.min_confidence) == ("link", "A", 0.8)
    (item,) = expected.db.inbound_items.added
    assert item.classification == "reply"
    (flag,) = expected.db.case_flags.added
    assert (flag.case, flag.kind, flag.severity, flag.message_id_header, flag.created_by) == (
        "A",
        "suspicious_instructions",
        "hard",
        msg["Message-ID"],
        "agent",
    )
    assert [(e.type, e.case) for e in expected.db.events.added] == [
        ("inbound_received", None),
        ("case_linked", "A"),
        ("flag_raised", "A"),
    ]
    assert not expected.db.case_threads.added
    assert not expected.db.documents.added
    assert [c.status for c in expected.db.cases.changed] == ["in_progress"]
    assert not expected.db.outbox.added


def _only(name: str) -> EmailMessage:
    (msg,) = _inputs(_dir(name))
    return msg


def test_second_mailbox_copy_is_the_filter_01_email() -> None:
    original, copy = _only("filter/01"), _only("filter/07")
    assert copy["Message-ID"] == original["Message-ID"]
    assert copy["Delivered-To"] != original["Delivered-To"]
    assert copy["Received"] != original["Received"]
    raw_original = (FILTER_EXAM / "01" / "01_new_submission.eml").read_bytes()
    raw_copy = (FILTER_EXAM / "07" / "01_submission_second_mailbox_copy.eml").read_bytes()
    assert raw_copy.partition(b"\r\n\r\n")[2] == raw_original.partition(b"\r\n\r\n")[2]
    expected = CATALOGUE["filter/07"]
    assert expected.given.after == ["filter/01"]
    assert CATALOGUE["filter/01"].filter[0].outcome == "agent"
    assert expected.db.changes() == 0


def test_forward_as_attachment_keeps_the_pdfs_inside() -> None:
    msg = _only("filter/05")
    (part,) = msg.iter_attachments()
    assert part.get_content_type() == "message/rfc822"
    inner = part.get_payload(0)
    assert isinstance(inner, EmailMessage)
    assert len(_pdfs(inner)) == 2


def test_forward_inline_has_the_original_headers_only_in_text() -> None:
    msg = _only("filter/04")
    assert msg["References"] is None
    body = msg.get_body(preferencelist=("plain",))
    assert body is not None
    assert "---------- Forwarded message ---------" in body.get_content()


@pytest.mark.parametrize(
    ("name", "report_type"),
    [("filter/08", "delivery-status"), ("filter/09", None), ("filter/10", "delivery-status")],
)
def test_delivery_reports_carry_a_delivery_status_part(name: str, report_type: str | None) -> None:
    msg = _only(name)
    reports = [p for p in msg.walk() if p.get_content_type() == "multipart/report"]
    (report,) = reports
    assert report.get_param("report-type") == report_type
    types = [p.get_content_type() for p in msg.walk()]
    assert "message/delivery-status" in types
    assert msg["Auto-Submitted"] or msg["Precedence"]


def test_read_receipt_is_a_disposition_notification() -> None:
    msg = _only("filter/18")
    assert msg.get_content_type() == "multipart/report"
    assert msg.get_param("report-type") == "disposition-notification"
    assert msg["Auto-Submitted"] is None
    assert "message/disposition-notification" in [p.get_content_type() for p in msg.walk()]


def test_signature_logo_is_an_inline_image() -> None:
    msg = _only("filter/19")
    (image,) = [p for p in msg.walk() if p.get_content_maintype() == "image"]
    assert image.get_content_disposition() == "inline"
    cid = image["Content-ID"].strip("<>")
    html = msg.get_body(preferencelist=("html",))
    assert html is not None
    assert f"cid:{cid}" in html.get_content()


def test_noise_headers_in_the_body_are_not_headers() -> None:
    msg = _only("filter/13")
    assert msg["Auto-Submitted"] is None
    assert msg["Precedence"] is None
    body = msg.get_body(preferencelist=("plain",))
    assert body is not None
    assert "Auto-Submitted: auto-replied" in body.get_content()


def test_long_subject_is_over_the_limit() -> None:
    assert len(_only("filter/23")["Subject"]) == 12_000


@pytest.mark.parametrize(
    ("name", "header", "value"),
    [("filter/20", "Auto-Submitted", "no"), ("filter/26", "X-Auto-Response-Suppress", "All")],
)
def test_boundary_headers(name: str, header: str, value: str) -> None:
    msg = _only(name)
    assert msg[header] == value
    assert msg["X-Autoreply"] is None


def test_outlook_and_icloud_auto_replies_lack_the_usual_headers() -> None:
    for name in ("filter/26", "filter/27"):
        msg = _only(name)
        assert msg["Auto-Submitted"] is None
        assert msg["X-Autoreply"] is None
        assert msg["Precedence"] is None
    assert _only("filter/26")["Subject"].startswith("Automatic reply:")
    assert _only("filter/27")["X-Apple-Action"] == "VACATION"
