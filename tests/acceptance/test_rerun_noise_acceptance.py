"""Acceptance tests: the filter's rerun after a crash. The same email is checked for noise again.

Each test names the rule of the step's contract it checks (rule1-rule4) in its name; the tests
of `IntakeApiClient.stored_email` are named `test_stored_email_...`.

A crash between storing an email and recording its noise decision is simulated by storing the
email through the API first (`IntakeApiClient.store`) and then running the filter on it. The
`db` tests run `run_filter` against the real API on the test database with the filter's key;
the other tests use the pure `same_email` or a fake API behind `httpx.MockTransport`, so they
need no database.
"""

import dataclasses
import hashlib
import json
import uuid
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from factories import API_KEYS, FIXTURES, ListSource, seed_case
from mca_intake.adapters.base import Attachment, InboundItem
from mca_intake.adapters.folder import parse_eml
from mca_intake.adapters.intake_api import (
    ApiRejected,
    ApiUnavailable,
    IntakeApiClient,
    IntakeApiError,
    StoredEmail,
)
from mca_intake.core.filter import FilterResult, run_filter, same_email
from mca_intake.db.models import Event, InboundItemRecord
from mca_intake.domain import EventType, Role

T0 = datetime(2026, 12, 1, 15, 0, tzinfo=UTC)
CASE_THREAD = "<case-thread@rerun.example>"
AUTO_REPLY = (("X-Autoreply", "yes"),)
HEADERS = (
    ("From", "someone@x.example"),
    ("Subject", "Out of office"),
    ("Auto-Submitted", "auto-replied"),
)
PDF = Attachment("bank.pdf", "application/pdf", b"%PDF-1 statement")
CSV = Attachment("ledger.csv", "text/csv", b"a,b\n1,2\n")


def sha(attachment: Attachment) -> str:
    return hashlib.sha256(attachment.content).hexdigest()


def email(
    *headers: tuple[str, str],
    message_id: str | None = None,
    references: tuple[str, ...] = (),
    attachments: tuple[Attachment, ...] = (),
) -> InboundItem:
    own_id = message_id or f"<{uuid.uuid4()}@rerun.example>"
    return InboundItem(
        source="folder",
        external_id=own_id,
        sender="someone@x.example",
        received_at=T0,
        body="I am away until Monday.",
        thread_key=references[0] if references else own_id,
        message_id=own_id,
        references=references,
        subject="Out of office",
        headers=headers,
        attachments=attachments,
        part_types=("text/plain",),
    )


def stored(item: InboundItem, classification: str | None = None, **changes: Any) -> StoredEmail:
    """What the API keeps of `item`, with `changes` applied."""
    values: dict[str, Any] = {
        "classification": classification,
        "headers": item.headers,
        "attachment_sha256s": tuple(a.sha256 for a in item.attachments),
        "raw_sha256": None,
    }
    values.update(changes)
    return StoredEmail(**values)


# --- rule 1: same email = same headers in order, same attachment hashes in order ------------


def test_rule1_stored_email_is_a_frozen_dataclass_with_the_contract_fields() -> None:
    value = StoredEmail(
        classification=None, headers=HEADERS, attachment_sha256s=(sha(PDF),), raw_sha256=None
    )

    assert dataclasses.is_dataclass(StoredEmail)
    assert {f.name for f in dataclasses.fields(value)} == {
        "classification",
        "headers",
        "attachment_sha256s",
        "raw_sha256",
    }
    with pytest.raises(dataclasses.FrozenInstanceError):
        value.classification = "noise"  # type: ignore[misc]  # frozen: assignment must fail


def test_rule1_email_with_its_own_headers_and_attachments_is_the_same() -> None:
    item = email(*HEADERS, attachments=(PDF, CSV))

    assert same_email(item, stored(item)) is True


def test_rule1_email_without_headers_or_attachments_matches_an_empty_stored_email() -> None:
    item = email()

    assert same_email(item, stored(item, headers=(), attachment_sha256s=())) is True


@pytest.mark.parametrize("classification", [None, "noise", "new_application", "reply"])
def test_rule1_classification_of_the_stored_email_does_not_change_sameness(
    classification: str | None,
) -> None:
    item = email(*HEADERS, attachments=(PDF,))

    assert same_email(item, stored(item, classification)) is True


def test_rule1_fields_outside_headers_and_attachment_hashes_do_not_change_sameness() -> None:
    item = email(*HEADERS, attachments=(PDF,))
    other = replace(
        item,
        external_id="sha256:" + "c" * 64,
        body="another body",
        subject="another subject",
        sender="else@x.example",
        attachments=(Attachment("renamed.bin", "application/octet-stream", PDF.content),),
    )

    assert same_email(other, stored(item)) is True


OTHER_HEADERS: dict[str, tuple[tuple[str, str], ...]] = {
    "value_differs": (HEADERS[0], HEADERS[1], ("Auto-Submitted", "auto-generated")),
    "value_has_a_space": (HEADERS[0], HEADERS[1], ("Auto-Submitted", " auto-replied")),
    "name_case_differs": (HEADERS[0], HEADERS[1], ("auto-submitted", "auto-replied")),
    "order_differs": (HEADERS[2], HEADERS[0], HEADERS[1]),
    "one_more_header": (*HEADERS, ("X-Autoreply", "yes")),
    "one_header_less": HEADERS[:2],
    "header_repeated": (*HEADERS, HEADERS[2]),
    "no_headers": (),
}


@pytest.mark.parametrize("headers", OTHER_HEADERS.values(), ids=OTHER_HEADERS.keys())
def test_rule1_other_headers_are_not_the_same_email(
    headers: tuple[tuple[str, str], ...],
) -> None:
    item = email(*HEADERS, attachments=(PDF,))

    assert same_email(item, stored(item, headers=headers)) is False
    assert same_email(replace(item, headers=headers), stored(item)) is False


OTHER_FILES: dict[str, tuple[str, ...]] = {
    "order_differs": (sha(CSV), sha(PDF)),
    "one_more_file": (sha(PDF), sha(CSV), sha(CSV)),
    "one_file_less": (sha(PDF),),
    "other_file": (sha(PDF), "0" * 64),
    "no_files": (),
}


@pytest.mark.parametrize("hashes", OTHER_FILES.values(), ids=OTHER_FILES.keys())
def test_rule1_other_attachment_hashes_are_not_the_same_email(hashes: tuple[str, ...]) -> None:
    item = email(*HEADERS, attachments=(PDF, CSV))

    assert same_email(item, stored(item, attachment_sha256s=hashes)) is False


def test_rule1_stored_hashes_without_attachments_on_the_email_are_not_the_same() -> None:
    item = email(*HEADERS)

    assert same_email(item, stored(item, attachment_sha256s=(sha(PDF),))) is False


# --- stored_email: parsing of GET /inbound/{id} ---------------------------------------------

ITEM_ID = uuid.uuid4()
SHA_A = "a" * 64
SHA_B = "b" * 64


def answer(**changes: Any) -> dict[str, Any]:
    """A full `GET /inbound/{id}` answer, with `changes` applied (`None` drops a field)."""
    body: dict[str, Any] = {
        "id": str(ITEM_ID),
        "source": "folder",
        "external_id": "<x@rerun.example>",
        "sender": "someone@x.example",
        "subject": "Out of office",
        "received_at": "2026-12-01T15:00:00Z",
        "classification": "noise",
        "body": "I am away.",
        "headers": [["From", "someone@x.example"], ["X-Autoreply", "yes"]],
        "attachments": [
            {"filename": "b.pdf", "content_type": "application/pdf", "size": 3, "sha256": SHA_B},
            {"filename": "a.pdf", "content_type": "application/pdf", "size": 2, "sha256": SHA_A},
        ],
        "raw_sha256": None,
    }
    for key, value in changes.items():
        if value is None and key not in {"classification", "raw_sha256"}:
            del body[key]
        else:
            body[key] = value
    return body


def fake_api(
    body: object, seen: list[httpx.Request] | None = None, *, raw: bytes | None = None
) -> IntakeApiClient:
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        if raw is not None:
            return httpx.Response(200, content=raw)
        return httpx.Response(200, json=body)

    http = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://api.test")
    return IntakeApiClient(http, api_key=SecretStr(API_KEYS[Role.FILTER]))


def test_stored_email_parses_classification_headers_and_hashes_in_order() -> None:
    seen: list[httpx.Request] = []

    result = fake_api(answer(), seen).stored_email(ITEM_ID)

    assert result == StoredEmail(
        classification="noise",
        headers=(("From", "someone@x.example"), ("X-Autoreply", "yes")),
        attachment_sha256s=(SHA_B, SHA_A),
        raw_sha256=None,
    )
    assert isinstance(result.headers, tuple)
    assert all(isinstance(pair, tuple) for pair in result.headers)
    assert isinstance(result.attachment_sha256s, tuple)
    assert [(r.method, r.url.path) for r in seen] == [("GET", f"/inbound/{ITEM_ID}")]
    assert seen[0].headers["Authorization"] == f"Bearer {API_KEYS[Role.FILTER]}"


def test_stored_email_of_an_undecided_email_without_headers_or_files() -> None:
    body = answer(classification=None, headers=[], attachments=[])

    assert fake_api(body).stored_email(ITEM_ID) == StoredEmail(
        classification=None, headers=(), attachment_sha256s=(), raw_sha256=None
    )


WRONG_SHAPES: dict[str, object] = {
    "list": [answer()],
    "string": "classification",
    "null": None,
    "no_classification": {k: v for k, v in answer().items() if k != "classification"},
    "no_headers": answer(headers=None),
    "no_attachments": answer(attachments=None),
    "classification_is_a_list": answer(classification=["noise"]),
    "headers_is_an_object": answer(headers={"From": "someone@x.example"}),
    "headers_is_a_string": answer(headers="From: someone@x.example"),
    "header_pair_of_three": answer(headers=[["From", "someone@x.example", "extra"]]),
    "header_pair_of_one": answer(headers=[["From"]]),
    "header_value_null": answer(headers=[["From", None]]),
    "header_is_an_object": answer(headers=[{"name": "From", "value": "x"}]),
    "attachments_is_an_object": answer(attachments={"sha256": SHA_A}),
    "attachment_without_sha256": answer(attachments=[{"filename": "a.pdf"}]),
    "attachment_sha256_null": answer(attachments=[{"filename": "a.pdf", "sha256": None}]),
    "attachment_is_a_string": answer(attachments=[SHA_A]),
}


@pytest.mark.parametrize("body", WRONG_SHAPES.values(), ids=WRONG_SHAPES.keys())
def test_stored_email_answer_of_the_wrong_shape_is_an_unexpected_response_error(
    body: object,
) -> None:
    with pytest.raises(IntakeApiError, match="unexpected response") as raised:
        fake_api(body).stored_email(ITEM_ID)

    assert not isinstance(raised.value, ApiRejected | ApiUnavailable)


def test_stored_email_empty_answer_is_an_intake_api_error() -> None:
    with pytest.raises(IntakeApiError) as raised:
        fake_api(None, raw=b"").stored_email(ITEM_ID)

    assert not isinstance(raised.value, ApiRejected | ApiUnavailable)


def test_client_has_no_classification_call_any_more() -> None:
    assert not hasattr(IntakeApiClient, "classification")


# --- rules 2-4 on a fake API, no database ---------------------------------------------------

CASE = uuid.uuid4()


class FakeApi:
    """Answers the filter's calls for one email that is already stored as `kept`."""

    def __init__(self, kept: InboundItem, *, classification: str | None = None) -> None:
        self.item_id = uuid.uuid4()
        self.kept = kept
        self.classification = classification
        self.candidates: list[uuid.UUID] = []
        self.calls: list[tuple[str, str, Any]] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "PUT" and path.startswith("/blobs/"):
            self.calls.append((request.method, path, None))
            return httpx.Response(201)
        body = json.loads(request.content) if request.content else None
        self.calls.append((request.method, path, body))
        if request.method == "POST" and path == "/inbound":
            return httpx.Response(200, json={"id": str(self.item_id), "duplicate": True})
        if path.endswith("/candidates"):
            found = [
                {"case_id": str(c), "match": "references", "open": True} for c in self.candidates
            ]
            return httpx.Response(200, json=found)
        if path.endswith("/decision"):
            return httpx.Response(201, json={})
        return httpx.Response(200, json=self._full())

    def _full(self) -> dict[str, Any]:
        return answer(
            id=str(self.item_id),
            classification=self.classification,
            headers=[[n, v] for n, v in self.kept.headers],
            attachments=[
                {
                    "filename": a.filename,
                    "content_type": a.content_type,
                    "size": a.size,
                    "sha256": a.sha256,
                }
                for a in self.kept.attachments
            ],
        )

    def client(self) -> IntakeApiClient:
        http = httpx.Client(transport=httpx.MockTransport(self.handle), base_url="http://api")
        return IntakeApiClient(http, api_key=SecretStr(API_KEYS[Role.FILTER]))

    def decisions(self) -> list[Any]:
        return [body for method, path, body in self.calls if path.endswith("/decision")]

    def run(self, item: InboundItem) -> FilterResult:
        (result,) = run_filter(ListSource(item), self.client())
        return result


def test_rule2_fake_same_undecided_auto_reply_is_noise_with_one_decision() -> None:
    item = email(*AUTO_REPLY)
    fake = FakeApi(item)

    result = fake.run(item)

    assert (result.outcome, result.reason) == ("noise", "X-Autoreply: yes")
    assert result.inbound_item_id == fake.item_id
    assert len(fake.decisions()) == 1
    assert fake.decisions()[0]["kind"] == "noise"
    assert fake.decisions()[0]["case_id"] is None
    assert fake.decisions()[0]["reason"] == "X-Autoreply: yes"


def test_rule2_fake_same_undecided_auto_reply_records_the_candidate_case() -> None:
    item = email(*AUTO_REPLY, references=(CASE_THREAD,))
    fake = FakeApi(item)
    fake.candidates = [CASE, uuid.uuid4()]

    result = fake.run(item)

    assert result.outcome == "noise"
    assert result.candidate_case_ids[0] == CASE
    assert [d["case_id"] for d in fake.decisions()] == [str(CASE)]


def test_rule2_fake_same_undecided_email_without_noise_signs_goes_to_the_agent() -> None:
    item = email(("Subject", "Application"))
    fake = FakeApi(item)
    fake.candidates = [CASE]

    result = fake.run(item)

    assert (result.outcome, result.candidate_case_ids) == ("agent", (CASE,))
    assert fake.decisions() == []


def test_rule2_fake_same_undecided_auto_reply_with_a_file_is_not_noise() -> None:
    item = email(*AUTO_REPLY, attachments=(PDF,))
    fake = FakeApi(item)

    assert fake.run(item).outcome == "agent"
    assert fake.decisions() == []


@pytest.mark.parametrize(
    "copy_of",
    [
        lambda i: replace(i, headers=(("X-Autoreply", "no"),)),
        lambda i: replace(i, headers=(*i.headers, ("Precedence", "bulk"))),
        lambda i: replace(i, headers=()),
    ],
    ids=["other_value", "added_header", "no_headers"],
)
def test_rule3_fake_copy_with_other_headers_goes_to_the_agent(
    copy_of: Callable[[InboundItem], InboundItem],
) -> None:
    fake = FakeApi(email(*AUTO_REPLY))

    result = fake.run(copy_of(fake.kept))

    assert (result.outcome, result.reason) == ("agent", "")
    assert fake.decisions() == []


def test_rule3_fake_copy_with_added_auto_reply_signs_goes_to_the_agent() -> None:
    fake = FakeApi(email(("Subject", "Application")))

    result = fake.run(replace(fake.kept, headers=(*fake.kept.headers, *AUTO_REPLY)))

    assert result.outcome == "agent"
    assert fake.decisions() == []


def test_rule3_fake_copy_without_the_stored_files_goes_to_the_agent() -> None:
    fake = FakeApi(email(*AUTO_REPLY, attachments=(PDF,)))

    result = fake.run(replace(fake.kept, attachments=()))

    assert result.outcome == "agent"
    assert fake.decisions() == []


@pytest.mark.parametrize("classification", ["noise", "new_application", "reply"])
def test_rule4_fake_decided_duplicate_makes_no_candidates_or_decision_call(
    classification: str,
) -> None:
    item = email(*AUTO_REPLY)
    fake = FakeApi(item, classification=classification)

    result = fake.run(item)

    assert (result.outcome, result.reason) == ("duplicate", "duplicate")
    assert result.candidate_case_ids == ()
    assert [(m, p) for m, p, _ in fake.calls] == [
        ("POST", "/inbound"),
        ("GET", f"/inbound/{fake.item_id}"),
    ]


# --- rules 2-4 on the real API --------------------------------------------------------------


@pytest.fixture
def filter_client(client_as: Callable[[Role], TestClient]) -> TestClient:
    return client_as(Role.FILTER)


@pytest.fixture
def requests(filter_client: TestClient) -> list[httpx.Request]:
    sent: list[httpx.Request] = []
    filter_client.event_hooks = {"request": [sent.append], "response": []}
    return sent


@pytest.fixture
def api(filter_client: TestClient, requests: list[httpx.Request]) -> IntakeApiClient:
    return IntakeApiClient(filter_client)


def decision_calls(requests: list[httpx.Request]) -> list[httpx.Request]:
    return [r for r in requests if r.url.path.endswith("/decision")]


def noise_events(session: Session) -> int:
    query = select(func.count()).select_from(Event).where(Event.type == EventType.NOISE_RECEIVED)
    return session.scalar(query) or 0


def record(session: Session, item_id: uuid.UUID | None) -> InboundItemRecord:
    found = session.get(InboundItemRecord, item_id)
    assert found is not None
    session.refresh(found)
    return found


def crash_after_store(api: IntakeApiClient, item: InboundItem) -> uuid.UUID:
    """The filter stored `item` and stopped before it recorded anything for it.

    As the filter does, the raw email's file is uploaded before the email is stored.
    """
    if item.raw_sha256 is not None:
        api.put_blob(item.raw_sha256, item.raw)
    first = api.store(item)
    assert first.duplicate is False
    return first.id


@pytest.mark.db
def test_stored_email_reads_back_what_the_api_stored(
    api: IntakeApiClient, client: TestClient
) -> None:
    item = email(*HEADERS, ("X-Autoreply", "yes"), attachments=(CSV, PDF))
    item_id = crash_after_store(api, item)

    got = api.stored_email(item_id)

    assert got == StoredEmail(
        classification=None,
        headers=item.headers,
        attachment_sha256s=(sha(CSV), sha(PDF)),
        raw_sha256=None,
    )
    assert same_email(item, got) is True
    assert client.get(f"/inbound/{item_id}").json()["classification"] is None


@pytest.mark.db
def test_stored_email_shows_the_classification_once_decided(
    api: IntakeApiClient,
) -> None:
    item = email(*AUTO_REPLY)
    (first,) = run_filter(ListSource(item), api)
    assert first.inbound_item_id is not None

    assert api.stored_email(first.inbound_item_id).classification == "noise"


@pytest.mark.db
def test_rule2_auto_reply_stored_before_a_crash_is_noise_on_rerun_with_one_decision(
    api: IntakeApiClient, session: Session, requests: list[httpx.Request]
) -> None:
    item = email(("Subject", "Away"), ("Auto-Submitted", "auto-replied"))
    item_id = crash_after_store(api, item)
    requests.clear()

    (result,) = run_filter(ListSource(item), api)

    assert (result.outcome, result.inbound_item_id) == ("noise", item_id)
    assert result.reason == "Auto-Submitted: auto-replied"
    assert len(decision_calls(requests)) == 1
    assert noise_events(session) == 1
    stored_row = record(session, item_id)
    assert (stored_row.decision, stored_row.classification) == ("noise", "noise")


@pytest.mark.db
def test_rule2_rerun_after_the_noise_rerun_is_a_duplicate_and_records_nothing_more(
    api: IntakeApiClient, session: Session, requests: list[httpx.Request]
) -> None:
    item = email(*AUTO_REPLY)
    crash_after_store(api, item)
    (noise,) = run_filter(ListSource(item), api)
    requests.clear()

    (again,) = run_filter(ListSource(item), api)

    assert noise.outcome == "noise"
    assert (again.outcome, again.inbound_item_id) == ("duplicate", noise.inbound_item_id)
    assert decision_calls(requests) == []
    assert noise_events(session) == 1


@pytest.mark.db
def test_rule2_exam_case_8_auto_reply_stored_before_a_crash_is_noise_on_rerun(
    api: IntakeApiClient, session: Session, requests: list[httpx.Request]
) -> None:
    item = parse_eml(FIXTURES / "case_08/01_auto_reply.eml", source="folder")
    item_id = crash_after_store(api, item)
    requests.clear()

    (result,) = run_filter(ListSource(item), api)

    assert (result.outcome, result.inbound_item_id) == ("noise", item_id)
    assert len(decision_calls(requests)) == 1
    assert record(session, item_id).classification == "noise"


@pytest.mark.db
def test_rule2_auto_reply_in_a_case_thread_records_noise_with_the_candidate_case(
    api: IntakeApiClient, session: Session, requests: list[httpx.Request]
) -> None:
    case_id = seed_case(session, thread_key=CASE_THREAD)
    item = email(*AUTO_REPLY, references=(CASE_THREAD,))
    item_id = crash_after_store(api, item)
    requests.clear()

    (result,) = run_filter(ListSource(item), api)

    assert (result.outcome, result.candidate_case_ids) == ("noise", (case_id,))
    assert len(decision_calls(requests)) == 1
    assert json.loads(decision_calls(requests)[0].content)["case_id"] == str(case_id)
    stored_row = record(session, item_id)
    assert (stored_row.classification, stored_row.case_id) == ("noise", case_id)


@pytest.mark.db
def test_rule2_mailing_without_a_case_stored_before_a_crash_is_noise_on_rerun(
    api: IntakeApiClient, session: Session
) -> None:
    item = email(("List-Id", "<news.x.example>"), ("Precedence", "bulk"))
    item_id = crash_after_store(api, item)

    (result,) = run_filter(ListSource(item), api)

    assert result.outcome == "noise"
    assert record(session, item_id).classification == "noise"


@pytest.mark.db
def test_rule2_mailing_in_a_case_thread_stored_before_a_crash_goes_to_the_agent(
    api: IntakeApiClient, session: Session, requests: list[httpx.Request]
) -> None:
    case_id = seed_case(session, thread_key=CASE_THREAD)
    item = email(("Precedence", "bulk"), references=(CASE_THREAD,))
    item_id = crash_after_store(api, item)
    requests.clear()

    (result,) = run_filter(ListSource(item), api)

    assert (result.outcome, result.candidate_case_ids) == ("agent", (case_id,))
    assert decision_calls(requests) == []
    assert record(session, item_id).classification is None


@pytest.mark.db
def test_rule2_same_email_without_noise_signs_goes_to_the_agent_again(
    api: IntakeApiClient, session: Session, requests: list[httpx.Request]
) -> None:
    item = email(("Subject", "Application for Marbleton Deli"), attachments=(PDF,))
    (first,) = run_filter(ListSource(item), api)
    requests.clear()

    (again,) = run_filter(ListSource(item), api)

    assert first.outcome == "agent"
    assert (again.outcome, again.inbound_item_id) == ("agent", first.inbound_item_id)
    assert decision_calls(requests) == []
    assert record(session, first.inbound_item_id).classification is None


@pytest.mark.db
def test_rule2_auto_reply_with_a_file_stored_before_a_crash_goes_to_the_agent(
    api: IntakeApiClient, session: Session, requests: list[httpx.Request]
) -> None:
    item = email(*AUTO_REPLY, attachments=(PDF,))
    item_id = crash_after_store(api, item)
    requests.clear()

    (result,) = run_filter(ListSource(item), api)

    assert result.outcome == "agent"
    assert decision_calls(requests) == []
    assert record(session, item_id).classification is None


COPIES: dict[str, Callable[[InboundItem], InboundItem]] = {
    "other_header_value": lambda i: replace(i, headers=(("Auto-Submitted", "auto-generated"),)),
    "headers_in_other_order": lambda i: replace(i, headers=tuple(reversed(i.headers))),
    "one_header_more": lambda i: replace(i, headers=(*i.headers, ("Received", "by mx2"))),
    "one_header_less": lambda i: replace(i, headers=i.headers[:1]),
    "other_mailbox_key": lambda i: replace(
        i, external_id="sha256:" + "d" * 64, headers=(*i.headers, ("Received", "by mx2"))
    ),
}


@pytest.mark.db
@pytest.mark.parametrize("copy_of", COPIES.values(), ids=COPIES.keys())
def test_rule3_copy_with_other_headers_of_an_auto_reply_stored_before_a_crash_goes_to_the_agent(
    api: IntakeApiClient,
    session: Session,
    requests: list[httpx.Request],
    copy_of: Callable[[InboundItem], InboundItem],
) -> None:
    original = email(("Auto-Submitted", "auto-replied"), ("Subject", "Away"))
    item_id = crash_after_store(api, original)
    requests.clear()

    (result,) = run_filter(ListSource(copy_of(original)), api)

    assert (result.outcome, result.inbound_item_id, result.reason) == ("agent", item_id, "")
    assert decision_calls(requests) == []
    assert noise_events(session) == 0
    assert record(session, item_id).classification is None


@pytest.mark.db
def test_rule3_copy_with_the_same_key_and_added_auto_reply_signs_goes_to_the_agent(
    api: IntakeApiClient, session: Session, requests: list[httpx.Request]
) -> None:
    original = email(("Subject", "Application"))
    item_id = crash_after_store(api, original)
    requests.clear()

    copy = replace(original, headers=(*original.headers, ("Auto-Submitted", "auto-replied")))
    (result,) = run_filter(ListSource(copy), api)

    assert (result.outcome, result.inbound_item_id) == ("agent", item_id)
    assert decision_calls(requests) == []
    assert record(session, item_id).classification is None


@pytest.mark.db
def test_rule3_copy_without_the_files_of_an_auto_reply_stored_before_a_crash_goes_to_the_agent(
    api: IntakeApiClient, session: Session, requests: list[httpx.Request]
) -> None:
    original = email(*AUTO_REPLY, attachments=(PDF,))
    item_id = crash_after_store(api, original)
    requests.clear()

    (result,) = run_filter(ListSource(replace(original, attachments=())), api)

    assert (result.outcome, result.inbound_item_id) == ("agent", item_id)
    assert decision_calls(requests) == []
    assert record(session, item_id).classification is None


@pytest.mark.db
@pytest.mark.parametrize(
    "files",
    [(CSV, PDF), (PDF, CSV, CSV), (CSV,)],
    ids=["other_order", "one_file_more", "other_file"],
)
def test_rule3_copy_with_other_files_goes_to_the_agent(
    api: IntakeApiClient,
    session: Session,
    requests: list[httpx.Request],
    files: tuple[Attachment, ...],
) -> None:
    original = email(*AUTO_REPLY, attachments=(PDF, CSV))
    item_id = crash_after_store(api, original)
    requests.clear()

    (result,) = run_filter(ListSource(replace(original, attachments=files)), api)

    assert (result.outcome, result.inbound_item_id) == ("agent", item_id)
    assert decision_calls(requests) == []
    assert record(session, item_id).classification is None


@pytest.mark.db
def test_rule4_rerun_of_a_noise_email_is_a_duplicate_with_no_candidates_or_decision_call(
    api: IntakeApiClient, session: Session, requests: list[httpx.Request]
) -> None:
    item = email(*AUTO_REPLY)
    (first,) = run_filter(ListSource(item), api)
    requests.clear()

    (again,) = run_filter(ListSource(item), api)

    assert first.outcome == "noise"
    assert (again.outcome, again.inbound_item_id, again.reason) == (
        "duplicate",
        first.inbound_item_id,
        "duplicate",
    )
    assert [(r.method, r.url.path) for r in requests] == [
        ("POST", "/inbound"),
        ("GET", f"/inbound/{first.inbound_item_id}"),
    ]
    assert noise_events(session) == 1


@pytest.mark.db
def test_rule4_copy_with_other_headers_of_a_decided_email_is_a_duplicate(
    api: IntakeApiClient, session: Session, requests: list[httpx.Request]
) -> None:
    item = email(*AUTO_REPLY)
    (first,) = run_filter(ListSource(item), api)
    requests.clear()

    (again,) = run_filter(ListSource(replace(item, headers=())), api)

    assert (again.outcome, again.inbound_item_id) == ("duplicate", first.inbound_item_id)
    assert not [r for r in requests if r.url.path.endswith(("/candidates", "/decision"))]
    assert record(session, first.inbound_item_id).classification == "noise"


@pytest.mark.db
def test_rule4_email_decided_by_someone_else_is_a_duplicate_even_if_it_is_noise(
    api: IntakeApiClient, client: TestClient, session: Session, requests: list[httpx.Request]
) -> None:
    case_id = seed_case(session, thread_key=CASE_THREAD)
    item = email(*AUTO_REPLY, references=(CASE_THREAD,))
    item_id = crash_after_store(api, item)
    decided = client.post(
        f"/inbound/{item_id}/decision",
        json={
            "kind": "link",
            "case_id": str(case_id),
            "confidence": None,
            "reason": "a person linked it",
        },
    )
    assert decided.status_code in {200, 201}, decided.text
    requests.clear()

    (result,) = run_filter(ListSource(item), api)

    assert (result.outcome, result.inbound_item_id) == ("duplicate", item_id)
    assert not [r for r in requests if r.url.path.endswith(("/candidates", "/decision"))]
    assert record(session, item_id).decision == "link"
    assert noise_events(session) == 0
