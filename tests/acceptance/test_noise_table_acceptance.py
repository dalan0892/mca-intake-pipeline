"""Acceptance tests: the noise signals are one table next to the noise decision.

Each test names the rule of the step's contract it checks (rule 1 to rule 3).

rule 1: `mca_intake.core.noise_signals.NOISE_SIGNALS` holds one row per signal, in a fixed
order, each with its `name` and `kind` (`auto_reply` or `bulk`, a mailing).
rule 2: `noise_reason(item, has_candidate)` lives in that module and decides as the filter
does: attachments and delivery reports are never noise, an auto-reply always is, a mailing only
without a candidate case; the reason is the same word for word.
rule 3: `docs/architecture.md` says adding a signal is one row and its test.

The new module is imported inside a fixture, so each test fails on its own while it is missing.
"""

import importlib
import uuid
from datetime import UTC, datetime
from types import ModuleType

import httpx
import pytest
from pydantic import SecretStr

from factories import API_KEYS, ROOT, ListSource, mock_api
from mca_intake.adapters.base import Attachment, InboundItem
from mca_intake.core.filter import REASON_LIMIT, run_filter
from mca_intake.domain import Role

MDN_LABEL = "Content-Type: multipart/report; report-type=disposition-notification"
OUTLOOK_SUBJECT = "Automatic reply: Marbleton Deli Corp"

ROW_NAMES = (
    "read_receipt",
    "outlook_automatic_reply",
    "apple_vacation",
    "auto_submitted",
    "x_autoreply",
    "x_autorespond",
    "precedence_auto_reply",
    "precedence_bulk",
    "list_id",
    "list_unsubscribe",
)

# Per row: the header it matches, the email's subject, and the reason it gives.
MATCHES = [
    pytest.param(
        ("Content-Type", "multipart/report; report-type=disposition-notification; boundary=b1"),
        "",
        MDN_LABEL,
        id="read_receipt",
    ),
    pytest.param(
        ("X-Auto-Response-Suppress", "All"),
        OUTLOOK_SUBJECT,
        "X-Auto-Response-Suppress: All",
        id="outlook_automatic_reply",
    ),
    pytest.param(
        ("X-Apple-Action", "VACATION"), "", "X-Apple-Action: VACATION", id="apple_vacation"
    ),
    pytest.param(
        ("Auto-Submitted", "auto-replied"), "", "Auto-Submitted: auto-replied", id="auto_submitted"
    ),
    pytest.param(("X-Autoreply", "yes"), "", "X-Autoreply: yes", id="x_autoreply"),
    pytest.param(("X-Autorespond", "yes"), "", "X-Autorespond: yes", id="x_autorespond"),
    pytest.param(
        ("Precedence", "auto_reply"), "", "Precedence: auto_reply", id="precedence_auto_reply"
    ),
    pytest.param(("Precedence", "bulk"), "", "Precedence: bulk", id="precedence_bulk"),
    pytest.param(
        ("List-Id", "<deals.lists.example>"), "", "List-Id: <deals.lists.example>", id="list_id"
    ),
    pytest.param(
        ("List-Unsubscribe", "<mailto:unsub@lists.example>"),
        "",
        "List-Unsubscribe: <mailto:unsub@lists.example>",
        id="list_unsubscribe",
    ),
]

# Per row: a header (and subject) close to the row's that it does not match.
NEAR_MISSES = [
    pytest.param(
        ("Content-Type", "multipart/mixed; report-type=disposition-notification; boundary=b1"),
        "",
        id="read_receipt",
    ),
    pytest.param(
        ("X-Auto-Response-Suppress", "All"), "Re: Marbleton Deli Corp", id="outlook_automatic_reply"
    ),
    pytest.param(("X-Apple-Action", "FORWARD"), "", id="apple_vacation"),
    pytest.param(("Auto-Submitted", "no"), "", id="auto_submitted"),
    pytest.param(("X-Autoreply-Count", "1"), "", id="x_autoreply"),
    pytest.param(("X-Autoresponder", "yes"), "", id="x_autorespond"),
    pytest.param(("Precedence", "normal"), "", id="precedence_auto_reply"),
    pytest.param(("Precedence", "first-class"), "", id="precedence_bulk"),
    pytest.param(("List-Archive", "<https://lists.example/deals>"), "", id="list_id"),
    pytest.param(
        ("List-Unsubscribe-Post", "List-Unsubscribe=One-Click"), "", id="list_unsubscribe"
    ),
]


@pytest.fixture
def noise_module() -> ModuleType:
    """The module `mca_intake.core.noise_signals`."""
    return importlib.import_module("mca_intake.core.noise_signals")


def noise_email(
    *headers: tuple[str, str],
    subject: str = "",
    attachments: tuple[Attachment, ...] = (),
    part_types: tuple[str, ...] = ("text/plain",),
) -> InboundItem:
    """An email with ordinary top headers, a `Subject` header, then `headers`."""
    own_id = f"<{uuid.uuid4()}@mail.example>"
    top = (
        ("From", "Priya Raman <priya@northlakecapital.example>"),
        ("Message-ID", own_id),
        ("Subject", subject),
    )
    return InboundItem(
        source="folder",
        external_id=own_id,
        sender="priya@northlakecapital.example",
        received_at=datetime(2026, 12, 8, 18, 5, tzinfo=UTC),
        message_id=own_id,
        thread_key=own_id,
        subject=subject,
        headers=(*top, *headers),
        attachments=attachments,
        part_types=part_types,
    )


# --- rule 1: one table, one row per signal, in order -----------------------------------------


def test_rule1_table_rows_are_named_in_order(noise_module: ModuleType) -> None:
    assert tuple(row.name for row in noise_module.NOISE_SIGNALS) == ROW_NAMES


def test_rule1_each_row_has_its_kind(noise_module: ModuleType) -> None:
    kinds = {row.name: row.kind for row in noise_module.NOISE_SIGNALS}

    assert kinds == {
        "read_receipt": "auto_reply",
        "outlook_automatic_reply": "auto_reply",
        "apple_vacation": "auto_reply",
        "auto_submitted": "auto_reply",
        "x_autoreply": "auto_reply",
        "x_autorespond": "auto_reply",
        "precedence_auto_reply": "auto_reply",
        "precedence_bulk": "bulk",
        "list_id": "bulk",
        "list_unsubscribe": "bulk",
    }


@pytest.mark.parametrize(("header", "subject", "reason"), MATCHES)
def test_rule1_row_matches_its_header(
    noise_module: ModuleType, header: tuple[str, str], subject: str, reason: str
) -> None:
    item = noise_email(header, subject=subject)

    assert noise_module.noise_reason(item, has_candidate=False) == reason


@pytest.mark.parametrize(("header", "subject"), NEAR_MISSES)
def test_rule1_row_does_not_match_a_near_miss(
    noise_module: ModuleType, header: tuple[str, str], subject: str
) -> None:
    item = noise_email(header, subject=subject)

    assert noise_module.noise_reason(item, has_candidate=False) is None


@pytest.mark.parametrize("value", ["junk", "list"])
def test_rule1_precedence_bulk_matches_junk_and_list(noise_module: ModuleType, value: str) -> None:
    item = noise_email(("Precedence", value))

    assert noise_module.noise_reason(item, has_candidate=False) == f"Precedence: {value}"


# --- rule 2: the decision next to the table --------------------------------------------------


@pytest.mark.parametrize(
    ("header", "subject", "reason"),
    [
        *MATCHES[:7],
        pytest.param(("Precedence", "bulk"), "", None, id="precedence_bulk"),
        pytest.param(("List-Id", "<deals.lists.example>"), "", None, id="list_id"),
        pytest.param(("List-Unsubscribe", "<mailto:u@l.example>"), "", None, id="list_unsubscribe"),
    ],
)
def test_rule2_with_a_candidate_only_auto_reply_rows_are_noise(
    noise_module: ModuleType, header: tuple[str, str], subject: str, reason: str | None
) -> None:
    item = noise_email(header, subject=subject)

    assert noise_module.noise_reason(item, has_candidate=True) == reason


def test_rule2_email_with_attachments_is_never_noise(noise_module: ModuleType) -> None:
    pdf = Attachment("statement.pdf", "application/pdf", b"%PDF-1.7 SAMPLE statement")
    item = noise_email(("Auto-Submitted", "auto-replied"), attachments=(pdf,))

    assert noise_module.noise_reason(item, has_candidate=False) is None


def test_rule2_delivery_report_is_never_noise(noise_module: ModuleType) -> None:
    item = noise_email(
        ("Content-Type", "multipart/report; report-type=delivery-status; boundary=b2"),
        ("Auto-Submitted", "auto-replied"),
        part_types=("multipart/report", "text/plain", "message/delivery-status"),
    )

    assert noise_module.noise_reason(item, has_candidate=False) is None


def test_rule2_reason_lists_signals_in_header_order_not_table_order(
    noise_module: ModuleType,
) -> None:
    item = noise_email(("List-Id", "<deals.lists.example>"), ("Auto-Submitted", "auto-replied"))

    reason = noise_module.noise_reason(item, has_candidate=False)

    assert reason == "List-Id: <deals.lists.example>; Auto-Submitted: auto-replied"


def test_rule2_long_reason_is_cut_with_an_ellipsis(noise_module: ModuleType) -> None:
    item = noise_email(*[("X-Autoreply", "yes")] * 300)

    reason = noise_module.noise_reason(item, has_candidate=False)

    assert len(reason) == REASON_LIMIT
    assert reason.startswith("X-Autoreply: yes; X-Autoreply: yes")
    assert reason.endswith("…")


def _run_filter(item: InboundItem, *, has_candidate: bool) -> tuple[str, str | None]:
    """The filter's outcome for `item` against a fake API, and its reason (`None` when empty)."""
    candidates = [{"case_id": str(uuid.uuid4()), "match": "references", "open": True}]

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/candidates"):
            return httpx.Response(200, json=candidates if has_candidate else [])
        if request.url.path == "/inbound":
            return httpx.Response(201, json={"id": str(uuid.uuid4()), "duplicate": False})
        return httpx.Response(201, json={})

    client = mock_api(answer, api_key=SecretStr(API_KEYS[Role.FILTER]))
    (result,) = run_filter(ListSource(item), client)
    return result.outcome, result.reason or None


@pytest.mark.parametrize(
    ("headers", "has_candidate", "outcome", "reason"),
    [
        pytest.param(
            (("Auto-Submitted", "auto-replied"),),
            True,
            "noise",
            "Auto-Submitted: auto-replied",
            id="auto-reply",
        ),
        pytest.param(
            (("Precedence", "list"),), False, "noise", "Precedence: list", id="mailing-alone"
        ),
        pytest.param((("Precedence", "list"),), True, "agent", None, id="mailing-with-candidate"),
        pytest.param((("X-Mailer", "Outlook 16.0"),), False, "agent", None, id="ordinary"),
    ],
)
def test_rule2_noise_reason_agrees_with_the_filter(
    noise_module: ModuleType,
    headers: tuple[tuple[str, str], ...],
    *,
    has_candidate: bool,
    outcome: str,
    reason: str | None,
) -> None:
    item = noise_email(*headers)

    assert _run_filter(item, has_candidate=has_candidate) == (outcome, reason)
    assert noise_module.noise_reason(item, has_candidate=has_candidate) == reason


# --- rule 3: adding a signal is one row and its test -----------------------------------------


def test_rule3_architecture_says_a_signal_is_one_row_and_its_test() -> None:
    text = " ".join((ROOT / "docs" / "architecture.md").read_text(encoding="utf-8").split())

    assert "Adding a noise signal is one row in `core/noise_signals.py` and its test" in text
