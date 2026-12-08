"""Code filter: stores every email through the API and decides only duplicates and noise.

The raw email and its attachments are uploaded to the file storage before the email is
stored, so a stored email never names a file the storage does not have.

Noise is judged by headers, and for an Outlook automatic reply by its subject too. Everything
else stays undecided for the agent, with its candidate cases: a thread or a reference never
decides by itself. An email the API already has with a decision is a duplicate. One it has
without a decision is compared with the stored email (by the raw email's sha256 when both have
one, else by headers and attachments): the same email (a rerun after a crash) is checked for
noise like a new one, while a copy goes to the agent, as the headers of a copy never decide for
the original.

An email the source or the API refuses for good (`SourceReject`, `ApiRejected` for the email or
one of its files) is set aside as `rejected` with a reason code and the run goes on; any other
API error stops the run.
"""

import logging
import re
import uuid
from dataclasses import dataclass
from email.message import Message
from typing import Literal

from mca_intake.adapters.base import InboundItem, Source, SourceReject
from mca_intake.adapters.intake_api import (
    ApiRejected,
    ApiUnavailable,
    IntakeApiClient,
    IntakeApiError,
    StoredEmail,
)

logger = logging.getLogger(__name__)

Outcome = Literal["duplicate", "noise", "agent", "rejected"]

_AUTO_REPLY_ANY_VALUE = {"x-autoreply", "x-autorespond"}
_BULK_ANY_VALUE = {"list-id", "list-unsubscribe"}
_BULK_PRECEDENCE = {"bulk", "junk", "list"}
REASON_LIMIT = 2000
"""The longest reason the Intake API accepts for a decision."""
_ELLIPSIS = "…"
_DELIVERY_STATUS_PART = "message/delivery-status"
_LINE_BREAKING = re.compile(r"[\\\x00-\x1f\x7f\x85\u2028\u2029]")
_DELIVERY_STATUS = "delivery-status"
_READ_RECEIPT = "disposition-notification"
_READ_RECEIPT_LABEL = "Content-Type: multipart/report; report-type=disposition-notification"
_OUTLOOK_REPLY_SUBJECT = "automatic reply:"


@dataclass(frozen=True, slots=True)
class FilterResult:
    """What the filter did with one email.

    A `rejected` email has `inbound_item_id` `None` and `reason` a code (`malformed_email`,
    `api_rejected_409`, `api_rejected_413`, `api_rejected_422`). Refused on upload or storage,
    it was not stored; refused on a later call, it stays stored as the API left it.
    """

    external_id: str
    inbound_item_id: uuid.UUID | None
    outcome: Outcome
    reason: str
    candidate_case_ids: tuple[uuid.UUID, ...]


Signal = Literal["auto_reply", "bulk"]


def _signal(name: str, value: str) -> Signal | None:
    key = name.strip().lower()
    token = value.strip().lower()
    if key == "auto-submitted":
        return "auto_reply" if token.split(";", 1)[0].strip() != "no" else None
    if key in _AUTO_REPLY_ANY_VALUE:
        return "auto_reply"
    if key in _BULK_ANY_VALUE:
        return "bulk"
    if key == "precedence":
        if token == "auto_reply":
            return "auto_reply"
        return "bulk" if token in _BULK_PRECEDENCE else None
    return None


def _is_report_type(name: str, value: str, report_type: str) -> bool:
    """Whether the header is a `multipart/report` Content-Type with this `report-type`.

    Only the `report-type` parameter itself counts (quoted or not, in any case), never the
    same text inside another parameter.
    """
    if name.strip().lower() != "content-type":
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


def _is_delivery_report_type(name: str, value: str) -> bool:
    return _is_report_type(name, value, _DELIVERY_STATUS)


def _client_auto_reply(name: str, value: str, subject: str) -> bool:
    """An Outlook or iCloud automatic reply, which carry none of the standard headers.

    Exchange sets `X-Auto-Response-Suppress` on ordinary emails too, so it marks an automatic
    reply only together with a subject that starts with `Automatic reply:`.
    """
    key = name.strip().lower()
    if key == "x-auto-response-suppress":
        return subject.lstrip().lower().startswith(_OUTLOOK_REPLY_SUBJECT)
    return key == "x-apple-action" and value.strip().lower() == "vacation"


def _labelled_signal(name: str, value: str, subject: str) -> tuple[Signal, str] | None:
    """The signal of one header and its label in the reason, or `None` when it has none.

    A read receipt (`report-type=disposition-notification`) counts as an auto-reply; its label
    leaves out the boundary and the other parameters.
    """
    if _is_report_type(name, value, _READ_RECEIPT):
        return "auto_reply", _READ_RECEIPT_LABEL
    if _client_auto_reply(name, value, subject):
        return "auto_reply", f"{name}: {value}"
    signal = _signal(name, value)
    return None if signal is None else (signal, f"{name}: {value}")


def _is_delivery_report(item: InboundItem) -> bool:
    """A delivery report by its `report-type`, or a multipart email with a delivery-status part.

    Some mail servers leave `report-type` out or wrap the report in another multipart, so a
    `message/delivery-status` part anywhere below a multipart top also marks a report.
    """
    if any(_is_delivery_report_type(n, v) for n, v in item.headers):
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
        labelled
        for n, v in item.headers
        if (labelled := _labelled_signal(n, v, item.subject)) is not None
    ]
    signals = {signal for signal, _ in found}
    if "auto_reply" not in signals and (has_candidate or "bulk" not in signals):
        return None
    reason = "; ".join(label for _, label in found)
    if len(reason) <= REASON_LIMIT:
        return reason
    return reason[: REASON_LIMIT - len(_ELLIPSIS)] + _ELLIPSIS


def same_email(item: InboundItem, stored: StoredEmail) -> bool:
    """Whether `item` is the stored email itself rather than a copy of it.

    When both have a raw email, it is when the raw sha256s are equal. Otherwise it is when the
    headers are equal exactly (names, values and order) and the attachment sha256s are equal in
    the same order.
    """
    if item.raw_sha256 is not None and stored.raw_sha256 is not None:
        return item.raw_sha256 == stored.raw_sha256
    hashes = tuple(attachment.sha256 for attachment in item.attachments)
    return item.headers == stored.headers and hashes == stored.attachment_sha256s


def _upload_files(item: InboundItem, api: IntakeApiClient) -> None:
    """Upload the raw email, when there is one, and every attachment to the file storage."""
    if item.raw_sha256 is not None:
        api.put_blob(item.raw_sha256, item.raw)
    for attachment in item.attachments:
        api.put_blob(attachment.sha256, attachment.content)


def _filter_one(item: InboundItem, api: IntakeApiClient) -> FilterResult:
    _upload_files(item, api)
    stored = api.store(item)
    copy = False
    if stored.duplicate:
        kept = api.stored_email(stored.id)
        if kept.classification is not None:
            return FilterResult(item.external_id, stored.id, "duplicate", "duplicate", ())
        copy = not same_email(item, kept)
    candidates = api.candidates(stored.id)
    case_ids = tuple(candidate.case_id for candidate in candidates)
    reason = None if copy else noise_reason(item, has_candidate=bool(case_ids))
    if reason is None:
        return FilterResult(item.external_id, stored.id, "agent", "", case_ids)
    api.record_noise(stored.id, case_ids[0] if case_ids else None, reason)
    return FilterResult(item.external_id, stored.id, "noise", reason, case_ids)


def _rejected(external_id: str, reason: str) -> FilterResult:
    return FilterResult(external_id, None, "rejected", reason, ())


def _filter_event(event: InboundItem | SourceReject, api: IntakeApiClient) -> FilterResult:
    """The result for one event of the source; only an error that is not about it escapes."""
    if isinstance(event, SourceReject):
        return _rejected(event.external_id, event.reason)
    where = f"(external_id={event.external_id})"
    try:
        return _filter_one(event, api)
    except ApiRejected as err:
        return _rejected(event.external_id, f"api_rejected_{err.status}")
    except ApiUnavailable as err:
        raise ApiUnavailable(f"{err} {where}") from err
    except IntakeApiError as err:
        raise IntakeApiError(f"{err} {where}") from err


def _rejection_code(result: FilterResult) -> str:
    """The reason code of a rejected email; empty otherwise, as a noise reason quotes headers."""
    return result.reason if result.outcome == "rejected" else ""


def _one_line(value: str) -> str:
    """`value` with backslashes, control characters and line breaks escaped, on one line."""
    return _LINE_BREAKING.sub(_escaped, value)


def _escaped(match: re.Match[str]) -> str:
    char = match.group()
    return "\\\\" if char == "\\" else f"\\x{ord(char):02x}"


def _log(result: FilterResult) -> None:
    """One line per email: the outcome and ids, and the code of a refusal; never content."""
    logger.info(
        "filter_email outcome=%s external_id=%s inbound_item_id=%s reason=%s",
        result.outcome,
        _one_line(result.external_id),
        result.inbound_item_id,
        _rejection_code(result),
    )


def run_filter(source: Source, api: IntakeApiClient) -> list[FilterResult]:
    """Store every email of the source and decide duplicates and noise, in source order.

    An email the source or the API refuses (409, 413, 422) gives a `rejected` result and the run
    goes on with the next one.

    Raises:
        ApiUnavailable: the API could not be reached or answered 429 or 5xx.
        IntakeApiError: the API failed otherwise (400, 401, 403, 404 ...). Either way the
            emails before it are done, and a re-run of the same source creates nothing twice.
    """
    results: list[FilterResult] = []
    for event in source.fetch_new():
        result = _filter_event(event, api)
        _log(result)
        results.append(result)
    return results
