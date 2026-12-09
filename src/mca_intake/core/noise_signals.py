"""Noise signals: the table of auto-reply and mailing headers, and the noise decision.

Each row of `NOISE_SIGNALS` is one signal: its name, its kind and a matcher of one header
(name, value) and the email's subject. A header takes the first row that matches it. Adding a
signal is one new row and its test.
"""

from collections.abc import Callable
from dataclasses import dataclass
from email.message import Message
from typing import Literal

from mca_intake.adapters.base import InboundItem

NoiseKind = Literal["auto_reply", "bulk"]
"""An auto-reply is always noise; a mailing (`bulk`) only when no case is a candidate."""

Matcher = Callable[[str, str, str], bool]
"""Whether one header (name, value) of an email with this subject carries the signal."""

REASON_LIMIT = 2000
"""The longest reason the Intake API accepts for a decision."""
_ELLIPSIS = "…"
_DELIVERY_STATUS_PART = "message/delivery-status"
_DELIVERY_STATUS = "delivery-status"
_READ_RECEIPT = "disposition-notification"
_READ_RECEIPT_LABEL = "Content-Type: multipart/report; report-type=disposition-notification"
_OUTLOOK_REPLY_SUBJECT = "automatic reply:"


@dataclass(frozen=True, slots=True)
class NoiseSignal:
    """One noise signal: a row of `NOISE_SIGNALS`.

    Attributes:
        name: the signal's name.
        kind: `auto_reply` or `bulk` (a mailing).
        matches: whether a header (name, value) of an email with a subject carries the signal.
        label: the header's fixed label in the reason; `None` labels it as `Name: value`.
    """

    name: str
    kind: NoiseKind
    matches: Matcher
    label: str | None = None

    def label_of(self, name: str, value: str) -> str:
        """The label of the header (name, value) in the reason."""
        return self.label if self.label is not None else f"{name}: {value}"


def _key(name: str) -> str:
    return name.strip().lower()


def _token(value: str) -> str:
    return value.strip().lower()


def _is_report_type(name: str, value: str, report_type: str) -> bool:
    """Whether the header is a `multipart/report` Content-Type with this `report-type`.

    Only the `report-type` parameter itself counts (quoted or not, in any case), never the
    same text inside another parameter.
    """
    if _key(name) != "content-type":
        return False
    header = Message()
    header["Content-Type"] = value
    if header.get_content_type() != "multipart/report":
        return False
    try:
        param = header.get_param("report-type")
    except ValueError:
        # A malformed parameter (such as an RFC 2231 index too long to read) matches nothing.
        return False
    if not isinstance(param, str):
        return False
    return param.strip().strip("\"'").lower() == report_type


def _read_receipt(name: str, value: str, _subject: str) -> bool:
    return _is_report_type(name, value, _READ_RECEIPT)


def _outlook_automatic_reply(name: str, _value: str, subject: str) -> bool:
    """An Outlook automatic reply, which carries none of the standard headers.

    Exchange sets `X-Auto-Response-Suppress` on ordinary emails too, so it marks an automatic
    reply only together with a subject that starts with `Automatic reply:`.
    """
    if _key(name) != "x-auto-response-suppress":
        return False
    return subject.lstrip().lower().startswith(_OUTLOOK_REPLY_SUBJECT)


def _apple_vacation(name: str, value: str, _subject: str) -> bool:
    """An iCloud vacation reply, which carries none of the standard headers."""
    return _key(name) == "x-apple-action" and _token(value) == "vacation"


def _auto_submitted(name: str, value: str, _subject: str) -> bool:
    """`Auto-Submitted` with any value but `no` (parameters after `;` left out)."""
    if _key(name) != "auto-submitted":
        return False
    return _token(value).split(";", 1)[0].strip() != "no"


def _x_autoreply(name: str, _value: str, _subject: str) -> bool:
    return _key(name) == "x-autoreply"


def _x_autorespond(name: str, _value: str, _subject: str) -> bool:
    return _key(name) == "x-autorespond"


def _precedence_auto_reply(name: str, value: str, _subject: str) -> bool:
    return _key(name) == "precedence" and _token(value) == "auto_reply"


def _precedence_bulk(name: str, value: str, _subject: str) -> bool:
    return _key(name) == "precedence" and _token(value) in {"bulk", "junk", "list"}


def _list_id(name: str, _value: str, _subject: str) -> bool:
    return _key(name) == "list-id"


def _list_unsubscribe(name: str, _value: str, _subject: str) -> bool:
    return _key(name) == "list-unsubscribe"


NOISE_SIGNALS: tuple[NoiseSignal, ...] = (
    NoiseSignal("read_receipt", "auto_reply", _read_receipt, _READ_RECEIPT_LABEL),
    NoiseSignal("outlook_automatic_reply", "auto_reply", _outlook_automatic_reply),
    NoiseSignal("apple_vacation", "auto_reply", _apple_vacation),
    NoiseSignal("auto_submitted", "auto_reply", _auto_submitted),
    NoiseSignal("x_autoreply", "auto_reply", _x_autoreply),
    NoiseSignal("x_autorespond", "auto_reply", _x_autorespond),
    NoiseSignal("precedence_auto_reply", "auto_reply", _precedence_auto_reply),
    NoiseSignal("precedence_bulk", "bulk", _precedence_bulk),
    NoiseSignal("list_id", "bulk", _list_id),
    NoiseSignal("list_unsubscribe", "bulk", _list_unsubscribe),
)
"""Every noise signal, one row each; a header takes the first row that matches it."""


def signal_of(name: str, value: str, subject: str) -> NoiseSignal | None:
    """The first row of `NOISE_SIGNALS` that matches the header, or `None` when none does."""
    return next((row for row in NOISE_SIGNALS if row.matches(name, value, subject)), None)


def _is_delivery_report(item: InboundItem) -> bool:
    """A delivery report by its `report-type`, or a multipart email with a delivery-status part.

    Some mail servers leave `report-type` out or wrap the report in another multipart, so a
    `message/delivery-status` part anywhere below a multipart top also marks a report.
    """
    if any(_is_report_type(n, v, _DELIVERY_STATUS) for n, v in item.headers):
        return True
    if not item.part_types or not item.part_types[0].startswith("multipart/"):
        return False
    return _DELIVERY_STATUS_PART in item.part_types[1:]


def noise_reason(item: InboundItem, has_candidate: bool) -> str | None:
    """Why the email is noise, or `None` when it is not.

    Noise is an auto-reply or a read receipt, or a mailing when no case is a candidate, judged
    by headers (and, for an Outlook automatic reply, the subject). An email with attachments or
    a delivery report is never noise. The reason lists every auto-reply and mailing header as
    `Name: value` (a read receipt as `Content-Type: multipart/report;
    report-type=disposition-notification`), in header order, joined by `; `, cut to
    `REASON_LIMIT` characters with a trailing `…` when longer.
    """
    if item.attachments or _is_delivery_report(item):
        return None
    found = [
        (row.kind, row.label_of(n, v))
        for n, v in item.headers
        if (row := signal_of(n, v, item.subject)) is not None
    ]
    kinds = {kind for kind, _ in found}
    if "auto_reply" not in kinds and (has_candidate or "bulk" not in kinds):
        return None
    reason = "; ".join(label for _, label in found)
    if len(reason) <= REASON_LIMIT:
        return reason
    return reason[: REASON_LIMIT - len(_ELLIPSIS)] + _ELLIPSIS
