"""Implementer's unit tests of the code filter's noise signals.

The acceptance tests of the step run against the real API and are written separately.
"""

from datetime import UTC, datetime

from mca_intake.adapters import InboundItem
from mca_intake.core.filter import noise_reason


def item(headers: tuple[tuple[str, str], ...]) -> InboundItem:
    return InboundItem(
        source="folder",
        external_id="<a@x>",
        sender="mike@summitbridgefunding.example",
        received_at=datetime(2026, 12, 2, 14, 5, 44, tzinfo=UTC),
        message_id="<a@x>",
        headers=headers,
    )


def test_malformed_content_type_parameter_is_not_a_read_receipt() -> None:
    malformed = "multipart/report; report-type=disposition-notification; x*" + "9" * 5000 + "=a"
    headers = (("Content-Type", "text/plain"), ("Content-Type", malformed))
    assert noise_reason(item(headers=headers), has_candidate=True) is None


def test_delivery_status_text_in_another_parameter_is_not_a_bounce() -> None:
    headers = (
        ("Auto-Submitted", "auto-replied"),
        ("Content-Type", "multipart/report; x-report-type=delivery-status"),
    )
    assert noise_reason(item(headers=headers), has_candidate=False) == (
        "Auto-Submitted: auto-replied"
    )
