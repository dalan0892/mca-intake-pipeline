"""Implementer's unit tests of the noise signal table.

The acceptance tests of the step are written separately.
"""

import pytest

from mca_intake.core.noise_signals import NOISE_SIGNALS, signal_of

READ_RECEIPT = "multipart/report; report-type=disposition-notification; boundary=b"


def test_table_lists_the_signals_in_order() -> None:
    assert [(row.name, row.kind) for row in NOISE_SIGNALS] == [
        ("read_receipt", "auto_reply"),
        ("outlook_automatic_reply", "auto_reply"),
        ("apple_vacation", "auto_reply"),
        ("auto_submitted", "auto_reply"),
        ("x_autoreply", "auto_reply"),
        ("x_autorespond", "auto_reply"),
        ("precedence_auto_reply", "auto_reply"),
        ("precedence_bulk", "bulk"),
        ("list_id", "bulk"),
        ("list_unsubscribe", "bulk"),
    ]


@pytest.mark.parametrize(
    ("name", "value", "subject", "expected"),
    [
        ("Content-Type", READ_RECEIPT, "", "read_receipt"),
        ("X-Auto-Response-Suppress", "All", " Automatic Reply: away", "outlook_automatic_reply"),
        ("X-Apple-Action", " Vacation ", "", "apple_vacation"),
        ("Auto-Submitted", "auto-replied; x=1", "", "auto_submitted"),
        ("X-Autoreply", "", "", "x_autoreply"),
        ("x-autorespond", "yes", "", "x_autorespond"),
        ("Precedence", "AUTO_REPLY", "", "precedence_auto_reply"),
        ("Precedence", "junk", "", "precedence_bulk"),
        ("List-Id", "<news.example>", "", "list_id"),
        (" List-Unsubscribe ", "<mailto:u@x>", "", "list_unsubscribe"),
    ],
)
def test_header_matches_its_row(name: str, value: str, subject: str, expected: str) -> None:
    row = signal_of(name, value, subject)
    assert row is not None
    assert row.name == expected


@pytest.mark.parametrize(
    ("name", "value", "subject"),
    [
        ("X-Auto-Response-Suppress", "All", "Re: offer"),
        ("Auto-Submitted", " No ; x=1", ""),
        ("Precedence", "first-class", ""),
        ("Content-Type", "multipart/report; report-type=delivery-status", ""),
        ("Subject", "Automatic reply: away", "Automatic reply: away"),
    ],
)
def test_header_without_a_signal_matches_no_row(name: str, value: str, subject: str) -> None:
    assert signal_of(name, value, subject) is None


def test_read_receipt_label_is_fixed() -> None:
    row = signal_of("Content-Type", READ_RECEIPT, "")
    assert row is not None
    assert row.label_of("Content-Type", READ_RECEIPT) == (
        "Content-Type: multipart/report; report-type=disposition-notification"
    )


def test_other_label_is_name_and_value() -> None:
    row = signal_of("List-Id", "<news.example>", "")
    assert row is not None
    assert row.label_of("List-Id", "<news.example>") == "List-Id: <news.example>"
