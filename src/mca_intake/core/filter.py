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
from typing import Literal

from mca_intake.adapters.base import InboundItem, Source, SourceReject
from mca_intake.adapters.intake_api import (
    ApiRejected,
    ApiUnavailable,
    IntakeApiClient,
    IntakeApiError,
    StoredEmail,
)
from mca_intake.core.noise_signals import REASON_LIMIT, noise_reason

__all__ = ["REASON_LIMIT", "FilterResult", "Outcome", "noise_reason", "run_filter", "same_email"]

logger = logging.getLogger(__name__)

Outcome = Literal["duplicate", "noise", "agent", "rejected"]

_LINE_BREAKING = re.compile(r"[\\\x00-\x1f\x7f\x85\u2028\u2029]")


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
