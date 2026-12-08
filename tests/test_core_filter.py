"""Code filter: acceptance tests, one or more per rule of the step's contract.

Each test name starts with the rule id it checks (F1-F5, N1-N6, Z1-Z3, A1, P1-P2).
`noise_reason` tests are pure; `run_filter` tests run against the real API on the test
database through `IntakeApiClient(TestClient(app))` with the filter's key, with every HTTP
request recorded.
"""

import json
import logging
import socket
import uuid
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from factories import FIXTURES, ListSource, bearer, seed_case
from mca_intake.adapters import Attachment, InboundItem, Source
from mca_intake.adapters.folder import parse_eml
from mca_intake.adapters.intake_api import IntakeApiClient, IntakeApiError
from mca_intake.core.filter import FilterResult, noise_reason, run_filter
from mca_intake.db.models import Case, InboundItemRecord, Outbox
from mca_intake.domain import Role

SUBMISSION_ID = "<CAJ7kd9Xq3vR2mN8pL4tY6wB1sZ0eH5fG2cK9uD3aQ7xV1nM4rT@mail.gmail.com>"
REQUEST_ID = "<CAKw2Rp8sJ5nB3xQ9vL1mT6yH4dF7gZ0cE2uA8kN5rW3pX9jS6Q@mail.gmail.com>"
CASE_8_REASON = "Auto-Submitted: auto-replied; Precedence: bulk; X-Autoreply: yes"
T0 = datetime(2026, 12, 1, 15, 0, tzinfo=UTC)
PDF = b"%PDF-1.7 synthetic statement"


def fixture_email(name: str) -> InboundItem:
    return parse_eml(FIXTURES / name, source="folder")


def case_1() -> InboundItem:
    return fixture_email("case_01/01_submission.eml")


def case_2() -> InboundItem:
    return fixture_email("case_02/01_reply_with_statement.eml")


def case_8() -> InboundItem:
    return fixture_email("case_08/01_auto_reply.eml")


def case_10() -> InboundItem:
    return fixture_email("case_10/01_new_company_in_thread.eml")


def case_18() -> InboundItem:
    return fixture_email("case_18/01_submission_underwriting_copy.eml")


def email(
    *headers: tuple[str, str],
    attachments: tuple[Attachment, ...] = (),
    subject: str = "Hello",
    body: str = "Hi there",
    message_id: str | None = None,
    references: tuple[str, ...] = (),
    in_reply_to: str | None = None,
) -> InboundItem:
    """A synthetic email whose top-level headers are exactly `headers`."""
    own_id = message_id or f"<{uuid.uuid4()}@x.example>"
    thread = references[0] if references else in_reply_to or own_id
    return InboundItem(
        source="folder",
        external_id=own_id,
        sender="someone@x.example",
        received_at=T0,
        body=body,
        thread_key=thread,
        attachments=attachments,
        message_id=own_id,
        in_reply_to=in_reply_to,
        references=references,
        subject=subject,
        headers=headers,
    )


def source(*items: InboundItem) -> Source:
    return ListSource(*items)


@pytest.fixture
def filter_client(client_as: Callable[[Role], TestClient]) -> TestClient:
    """The test client the filter calls the API through: it sends the filter's key."""
    return client_as(Role.FILTER)


@pytest.fixture
def requests(filter_client: TestClient) -> list[httpx.Request]:
    """Every request the filter sends through its test client, in order."""
    sent: list[httpx.Request] = []
    filter_client.event_hooks = {"request": [sent.append], "response": []}
    return sent


@pytest.fixture
def api(filter_client: TestClient, requests: list[httpx.Request]) -> IntakeApiClient:
    return IntakeApiClient(filter_client)


def body_of(request: httpx.Request) -> Any:
    return json.loads(request.content)


def calls(requests: list[httpx.Request]) -> list[tuple[str, str]]:
    return [(r.method, r.url.path) for r in requests]


def decision_calls(requests: list[httpx.Request], item_id: uuid.UUID) -> list[Any]:
    path = f"/inbound/{item_id}/decision"
    return [body_of(r) for r in requests if r.method == "POST" and r.url.path == path]


def add_case(
    session: Session,
    *,
    thread_key: str | None = SUBMISSION_ID,
    outbox_id: str | None = None,
    age_days: int = 0,
    company: str = "Marbleton Deli Corp",
    status: str = "in_progress",
) -> uuid.UUID:
    """A case of the folder source in the given thread, optionally with our sent email."""
    case_id = seed_case(
        session,
        status=status,
        sender="mike@summitbridgefunding.example",
        thread_key=thread_key,
        company_name=company,
        updated_at=T0 - timedelta(days=age_days),
    )
    if outbox_id is not None:
        session.add(Outbox(case_id=case_id, channel="email", message_id_header=outbox_id))
        session.flush()
    return case_id


def set_decision(session: Session, item_id: uuid.UUID, classification: str) -> None:
    """Mark a stored email as decided, as an earlier run of the agent would have."""
    session.execute(
        update(InboundItemRecord)
        .where(InboundItemRecord.id == item_id)
        .values(classification=classification)
    )
    session.flush()


def stored(client: TestClient, item_id: uuid.UUID) -> dict[str, Any]:
    response = client.get(f"/inbound/{item_id}")
    assert response.status_code == 200
    result: dict[str, Any] = response.json()
    return result


def new_ids(client: TestClient) -> list[str]:
    response = client.get("/inbound/new")
    assert response.status_code == 200
    return [entry["id"] for entry in response.json()]


def rows_with_message_id(session: Session, message_id: str) -> int:
    count = session.scalar(
        select(func.count())
        .select_from(InboundItemRecord)
        .where(InboundItemRecord.message_id == message_id)
    )
    return count or 0


# --- N1: auto-reply headers ------------------------------------------------------------


@pytest.mark.parametrize(
    "header",
    [
        ("Auto-Submitted", "auto-replied"),
        ("Auto-Submitted", "auto-generated"),
        ("Auto-Submitted", "auto-notified; owner-email=x@y.example"),
        ("X-Autoreply", "yes"),
        ("X-Autoreply", "no"),
        ("X-Autorespond", "anything"),
        ("Precedence", "auto_reply"),
    ],
)
def test_n1_auto_reply_header_is_noise(header: tuple[str, str]) -> None:
    reason = noise_reason(email(header), has_candidate=False)

    assert reason == f"{header[0]}: {header[1]}"


@pytest.mark.parametrize(
    "header",
    [
        ("Auto-Submitted", "no"),
        ("Auto-Submitted", "NO"),
        ("Auto-Submitted", "  no  "),
        ("Auto-Submitted", "no; comment=manual"),
        ("Precedence", "first-class"),
        ("X-Mailer", "Autoreply 2.0"),
    ],
)
def test_n1_header_that_is_not_an_auto_reply_sign_is_not_noise(header: tuple[str, str]) -> None:
    assert noise_reason(email(header), has_candidate=False) is None


@pytest.mark.parametrize(
    "header",
    [
        ("auto-submitted", "Auto-Replied"),
        ("AUTO-SUBMITTED", "AUTO-REPLIED"),
        ("x-autoreply", "yes"),
        ("x-AUTORESPOND", "1"),
        ("precedence", "Auto_Reply"),
        ("Precedence", "  auto_reply  "),
    ],
)
def test_n1_header_names_and_values_ignore_case_and_outer_spaces(
    header: tuple[str, str],
) -> None:
    assert noise_reason(email(header), has_candidate=False) is not None


def test_n1_auto_reply_is_noise_also_with_a_candidate_case() -> None:
    reason = noise_reason(email(("Auto-Submitted", "auto-replied")), has_candidate=True)

    assert reason == "Auto-Submitted: auto-replied"


# --- N2: mailing list headers -----------------------------------------------------------


@pytest.mark.parametrize(
    "header",
    [
        ("List-Id", "<news.vendor.example>"),
        ("List-Unsubscribe", "<mailto:unsubscribe@vendor.example>"),
        ("Precedence", "bulk"),
        ("Precedence", "junk"),
        ("Precedence", "list"),
        ("list-id", "<news.vendor.example>"),
        ("PRECEDENCE", "Bulk"),
    ],
)
def test_n2_mailing_list_header_without_candidate_is_noise(header: tuple[str, str]) -> None:
    reason = noise_reason(email(header), has_candidate=False)

    assert reason == f"{header[0]}: {header[1]}"


@pytest.mark.parametrize(
    "header",
    [
        ("List-Id", "<news.vendor.example>"),
        ("List-Unsubscribe", "<mailto:unsubscribe@vendor.example>"),
        ("Precedence", "bulk"),
    ],
)
def test_n2_mailing_list_header_with_candidate_is_not_noise(header: tuple[str, str]) -> None:
    assert noise_reason(email(header), has_candidate=True) is None


# --- N3: an email with attachments is never noise ---------------------------------------


@pytest.mark.parametrize(
    "headers",
    [
        (("Auto-Submitted", "auto-generated"),),
        (("X-Autoreply", "yes"),),
        (("List-Unsubscribe", "<mailto:u@bank.example>"), ("Precedence", "bulk")),
    ],
)
@pytest.mark.parametrize("has_candidate", [False, True])
def test_n3_email_with_attachments_is_never_noise(
    headers: tuple[tuple[str, str], ...], has_candidate: bool
) -> None:
    statement = Attachment(filename="statement.pdf", content_type="application/pdf", content=PDF)
    item = email(*headers, attachments=(statement,))

    assert noise_reason(item, has_candidate=has_candidate) is None


# --- N4: a delivery status report is not noise -------------------------------------------


@pytest.mark.parametrize(
    "content_type",
    [
        'multipart/report; report-type=delivery-status; boundary="b1"',
        'Multipart/Report; Report-Type=Delivery-Status; boundary="b1"',
        'multipart/report; boundary="b1"; report-type="delivery-status"',
    ],
)
def test_n4_bounce_of_our_email_is_not_noise(content_type: str) -> None:
    bounce = email(
        ("Auto-Submitted", "auto-replied"),
        ("Content-Type", content_type),
        subject="Undelivered Mail Returned to Sender",
        in_reply_to=REQUEST_ID,
    )

    assert noise_reason(bounce, has_candidate=False) is None
    assert noise_reason(bounce, has_candidate=True) is None


def test_n4_report_that_is_not_a_delivery_status_stays_noise() -> None:
    read_receipt = email(
        ("Auto-Submitted", "auto-replied"),
        ("Content-Type", 'multipart/report; report-type=disposition-notification; boundary="b"'),
    )

    assert noise_reason(read_receipt, has_candidate=False) == "Auto-Submitted: auto-replied"


# --- N5: how the signs combine ----------------------------------------------------------


@pytest.mark.parametrize(
    ("headers", "has_candidate", "is_noise"),
    [
        ((("X-Autoreply", "yes"),), False, True),
        ((("X-Autoreply", "yes"),), True, True),
        ((("List-Id", "<l.example>"),), False, True),
        ((("List-Id", "<l.example>"),), True, False),
        ((("X-Autoreply", "yes"), ("List-Id", "<l.example>")), True, True),
        ((), False, False),
        ((), True, False),
    ],
)
def test_n5_noise_is_auto_reply_or_list_without_candidate(
    headers: tuple[tuple[str, str], ...], has_candidate: bool, is_noise: bool
) -> None:
    reason = noise_reason(email(*headers), has_candidate=has_candidate)

    assert (reason is not None) is is_noise


def test_n5_case_8_auto_reply_is_noise_with_and_without_its_case() -> None:
    assert noise_reason(case_8(), has_candidate=True) == CASE_8_REASON
    assert noise_reason(case_8(), has_candidate=False) == CASE_8_REASON


@pytest.mark.parametrize("name", ["case_01", "case_02", "case_10", "case_18"])
def test_n5_real_submissions_and_replies_are_not_noise(name: str) -> None:
    [path] = (FIXTURES / name).glob("*.eml")
    item = parse_eml(path, source="folder")

    assert noise_reason(item, has_candidate=False) is None
    assert noise_reason(item, has_candidate=True) is None


# --- N6: subject and body do not matter -------------------------------------------------


@pytest.mark.parametrize(
    ("subject", "body"),
    [
        ("Out of office", "I am out of the office until Monday."),
        ("Automatic reply: Re: New Submission", "This is an automatic reply."),
        ("Unsubscribe", "You are receiving this because you subscribed to our list."),
    ],
)
def test_n6_subject_or_body_without_headers_is_not_noise(subject: str, body: str) -> None:
    assert noise_reason(email(subject=subject, body=body), has_candidate=False) is None


def test_n6_noise_headers_with_an_ordinary_subject_are_noise() -> None:
    item = email(("X-Autoreply", "yes"), subject="Re: New Submission", body="Statement below")

    assert noise_reason(item, has_candidate=False) == "X-Autoreply: yes"


# --- Z2: the reason text ----------------------------------------------------------------


def test_z2_reason_lists_signs_in_header_order_with_names_and_values_as_written() -> None:
    item = email(
        ("From", "bot@x.example"),
        ("x-autoreply", "YES"),
        ("Subject", "Away"),
        ("List-Id", "<team.x.example>"),
        ("auto-submitted", "Auto-Replied"),
    )

    assert noise_reason(item, has_candidate=False) == (
        "x-autoreply: YES; List-Id: <team.x.example>; auto-submitted: Auto-Replied"
    )


def test_z2_reason_leaves_out_headers_that_are_not_signs() -> None:
    item = email(
        ("Auto-Submitted", "no"),
        ("Precedence", "first-class"),
        ("X-Autorespond", "on"),
    )

    assert noise_reason(item, has_candidate=False) == "X-Autorespond: on"


def test_z2_reason_of_case_8_matches_the_contract_example() -> None:
    assert noise_reason(case_8(), has_candidate=True) == CASE_8_REASON


# --- run_filter against the API ---------------------------------------------------------


@pytest.mark.db
class TestRunFilter:
    # F1
    def test_f1_one_result_per_email_in_fetch_order(self, api: IntakeApiClient) -> None:
        items = [case_1(), case_8(), case_2()]

        results = run_filter(source(*items), api)

        assert [r.external_id for r in results] == [i.external_id for i in items]
        assert all(isinstance(r, FilterResult) for r in results)
        assert len({r.inbound_item_id for r in results}) == 3

    def test_f1_empty_source_gives_no_results_and_no_calls(
        self, api: IntakeApiClient, requests: list[httpx.Request]
    ) -> None:
        assert run_filter(source(), api) == []
        assert requests == []

    def test_f1_emails_are_stored_in_fetch_order(
        self, api: IntakeApiClient, requests: list[httpx.Request]
    ) -> None:
        items = [case_2(), case_1()]

        run_filter(source(*items), api)

        posted = [
            body_of(r)["external_id"] for r in requests if calls([r]) == [("POST", "/inbound")]
        ]
        assert posted == [i.external_id for i in items]

    # F2
    def test_f2_every_email_is_posted_once_with_its_fields(
        self, api: IntakeApiClient, requests: list[httpx.Request]
    ) -> None:
        item = case_1()

        run_filter(source(item), api)

        [post] = [r for r in requests if calls([r]) == [("POST", "/inbound")]]
        sent = body_of(post)
        assert sent["source"] == item.source
        assert sent["external_id"] == item.external_id
        assert sent["message_id"] == item.message_id
        assert sent["in_reply_to"] == item.in_reply_to
        assert sent["thread_key"] == item.thread_key
        assert sent["sender"] == item.sender
        assert sent["subject"] == item.subject
        assert sent["body"] == item.body
        assert datetime.fromisoformat(sent["received_at"]) == item.received_at
        assert sent["references"] == list(item.references)
        assert sent["headers"] == [list(pair) for pair in item.headers]
        assert sent["attachments"] == [
            {
                "filename": a.filename,
                "content_type": a.content_type,
                "size": a.size,
                "sha256": a.sha256,
            }
            for a in item.attachments
        ]

    def test_f2_reply_with_references_is_stored_as_it_came(
        self, api: IntakeApiClient, client: TestClient
    ) -> None:
        item = case_2()

        [result] = run_filter(source(item), api)

        saved = stored(client, result.inbound_item_id)
        assert saved["message_id"] == item.message_id
        assert saved["in_reply_to"] == item.in_reply_to
        assert saved["references"] == list(item.references)
        assert saved["thread_key"] == item.thread_key
        assert saved["headers"] == [list(pair) for pair in item.headers]
        assert [(a["filename"], a["sha256"], a["size"]) for a in saved["attachments"]] == [
            (a.filename, a.sha256, a.size) for a in item.attachments
        ]

    def test_f2_attachment_bytes_are_not_sent(
        self, api: IntakeApiClient, requests: list[httpx.Request]
    ) -> None:
        run_filter(source(case_1()), api)

        [post] = [r for r in requests if calls([r]) == [("POST", "/inbound")]]
        assert all(
            set(a) == {"filename", "content_type", "size", "sha256"}
            for a in body_of(post)["attachments"]
        )
        assert b"%PDF" not in post.content

    # F3
    def test_f3_email_the_api_refuses_is_rejected_and_the_run_goes_on(
        self, api: IntakeApiClient, client: TestClient, session: Session
    ) -> None:
        first = case_1()
        clash = replace(case_2(), external_id=first.external_id)
        last = email(message_id="<after-the-error@x.example>")

        results = run_filter(source(first, clash, last), api)

        assert [r.outcome for r in results] == ["agent", "rejected", "agent"]
        rejected = results[1]
        assert (rejected.external_id, rejected.inbound_item_id, rejected.reason) == (
            first.external_id,
            None,
            "api_rejected_409",
        )
        assert rows_with_message_id(session, SUBMISSION_ID) == 1
        assert rows_with_message_id(session, str(clash.message_id)) == 0
        assert rows_with_message_id(session, "<after-the-error@x.example>") == 1

    def test_f3_rerun_after_a_rejection_does_not_store_twice(
        self, api: IntakeApiClient, client: TestClient, session: Session
    ) -> None:
        first = case_1()
        clash = replace(case_2(), external_id=first.external_id)
        run_filter(source(first, clash), api)

        again, rejected = run_filter(source(first, clash), api)

        assert rows_with_message_id(session, SUBMISSION_ID) == 1
        assert rows_with_message_id(session, str(clash.message_id)) == 0
        assert again.outcome == "agent"
        assert rejected.outcome == "rejected"
        assert new_ids(client).count(str(again.inbound_item_id)) == 1

    # F4
    def test_f4_stored_email_with_a_decision_is_a_duplicate(
        self, api: IntakeApiClient, session: Session, requests: list[httpx.Request]
    ) -> None:
        [first] = run_filter(source(case_1()), api)
        set_decision(session, first.inbound_item_id, "new_application")
        requests.clear()

        [again] = run_filter(source(case_1()), api)

        assert again == FilterResult(
            external_id=case_1().external_id,
            inbound_item_id=first.inbound_item_id,
            outcome="duplicate",
            reason="duplicate",
            candidate_case_ids=(),
        )
        assert calls(requests) == [
            ("POST", "/inbound"),
            ("GET", f"/inbound/{first.inbound_item_id}"),
        ]

    def test_f4_case_18_copy_of_a_decided_email_is_a_duplicate(
        self, api: IntakeApiClient, session: Session, requests: list[httpx.Request]
    ) -> None:
        [first] = run_filter(source(case_1()), api)
        set_decision(session, first.inbound_item_id, "new_application")
        requests.clear()

        [copy] = run_filter(source(case_18()), api)

        assert copy.outcome == "duplicate"
        assert copy.inbound_item_id == first.inbound_item_id
        assert decision_calls(requests, first.inbound_item_id) == []
        assert ("GET", f"/inbound/{first.inbound_item_id}/candidates") not in calls(requests)

    def test_f4_noise_seen_again_is_a_duplicate_without_a_second_decision(
        self, api: IntakeApiClient, requests: list[httpx.Request]
    ) -> None:
        [first] = run_filter(source(case_8()), api)
        requests.clear()

        [again] = run_filter(source(case_8()), api)

        assert first.outcome == "noise"
        assert again.outcome == "duplicate"
        assert again.reason == "duplicate"
        assert decision_calls(requests, first.inbound_item_id) == []

    # F5
    def test_f5_case_18_copy_of_an_undecided_email_goes_to_the_agent_again(
        self, api: IntakeApiClient, client: TestClient, session: Session
    ) -> None:
        [first] = run_filter(source(case_1()), api)

        [copy] = run_filter(source(case_18()), api)

        assert copy.outcome == "agent"
        assert copy.reason == ""
        assert copy.inbound_item_id == first.inbound_item_id
        assert rows_with_message_id(session, SUBMISSION_ID) == 1
        assert new_ids(client).count(str(first.inbound_item_id)) == 1

    def test_f5_rerun_after_a_crash_records_the_stored_auto_reply_as_noise(
        self, api: IntakeApiClient, client: TestClient, requests: list[httpx.Request]
    ) -> None:
        item = case_8()
        interrupted = api.store(item)
        assert interrupted.duplicate is False
        requests.clear()

        [result] = run_filter(source(item), api)

        assert (result.outcome, result.reason) == ("noise", CASE_8_REASON)
        assert result.inbound_item_id == interrupted.id
        assert decision_calls(requests, interrupted.id) == [
            {"kind": "noise", "confidence": None, "case_id": None, "reason": CASE_8_REASON}
        ]
        assert stored(client, interrupted.id)["classification"] == "noise"

    def test_f5_same_email_twice_in_one_run_stores_it_once(
        self, api: IntakeApiClient, session: Session
    ) -> None:
        results = run_filter(source(case_1(), case_18()), api)

        assert [r.outcome for r in results] == ["agent", "agent"]
        assert results[0].inbound_item_id == results[1].inbound_item_id
        assert rows_with_message_id(session, SUBMISSION_ID) == 1

    # Z1
    def test_z1_noise_without_a_case_is_one_decision_with_null_case(
        self, api: IntakeApiClient, client: TestClient, requests: list[httpx.Request]
    ) -> None:
        [result] = run_filter(source(case_8()), api)

        assert decision_calls(requests, result.inbound_item_id) == [
            {
                "kind": "noise",
                "confidence": None,
                "case_id": None,
                "reason": CASE_8_REASON,
            }
        ]
        assert [
            r.headers.get("Authorization") for r in requests if r.url.path.endswith("/decision")
        ] == [bearer(Role.FILTER)["Authorization"]]
        saved = stored(client, result.inbound_item_id)
        assert saved["classification"] == "noise"
        assert saved["case_id"] is None
        assert str(result.inbound_item_id) not in new_ids(client)

    def test_z1_case_8_noise_goes_into_its_case_found_through_our_request(
        self,
        api: IntakeApiClient,
        client: TestClient,
        session: Session,
        requests: list[httpx.Request],
    ) -> None:
        case_id = add_case(session, outbox_id=REQUEST_ID)

        [result] = run_filter(source(case_8()), api)

        [decision] = decision_calls(requests, result.inbound_item_id)
        assert decision["case_id"] == str(case_id)
        assert decision["kind"] == "noise"
        assert "decided_by" not in decision
        assert decision["confidence"] is None
        assert stored(client, result.inbound_item_id)["case_id"] == str(case_id)
        assert session.get(Case, case_id).status == "in_progress"  # type: ignore[union-attr]

    def test_z1_noise_goes_into_the_first_of_several_candidates(
        self, api: IntakeApiClient, session: Session, requests: list[httpx.Request]
    ) -> None:
        older = add_case(session, age_days=5)
        newer = add_case(session, age_days=1, company="Queens Auto Repair LLC")
        noise = email(("X-Autoreply", "yes"), references=(SUBMISSION_ID,))

        [result] = run_filter(source(noise), api)

        assert result.candidate_case_ids == (newer, older)
        [decision] = decision_calls(requests, result.inbound_item_id)
        assert decision["case_id"] == str(newer)

    # Z3
    def test_z3_noise_result_carries_reason_and_all_candidates(
        self, api: IntakeApiClient, session: Session
    ) -> None:
        case_id = add_case(session, outbox_id=REQUEST_ID)

        [result] = run_filter(source(case_8()), api)

        assert result == FilterResult(
            external_id=case_8().external_id,
            inbound_item_id=result.inbound_item_id,
            outcome="noise",
            reason=CASE_8_REASON,
            candidate_case_ids=(case_id,),
        )

    def test_z3_noise_without_candidates_has_empty_candidates(self, api: IntakeApiClient) -> None:
        [result] = run_filter(source(case_8()), api)

        assert result.outcome == "noise"
        assert result.reason == CASE_8_REASON
        assert result.candidate_case_ids == ()

    # A1
    def test_a1_new_submission_goes_to_the_agent_without_candidates(
        self, api: IntakeApiClient, client: TestClient, requests: list[httpx.Request]
    ) -> None:
        [result] = run_filter(source(case_1()), api)

        assert result.outcome == "agent"
        assert result.reason == ""
        assert result.candidate_case_ids == ()
        assert decision_calls(requests, result.inbound_item_id) == []
        assert stored(client, result.inbound_item_id)["classification"] is None
        assert str(result.inbound_item_id) in new_ids(client)

    def test_a1_reply_in_a_case_thread_goes_to_the_agent_with_its_case(
        self,
        api: IntakeApiClient,
        client: TestClient,
        session: Session,
        requests: list[httpx.Request],
    ) -> None:
        case_id = add_case(session, outbox_id=REQUEST_ID)

        [result] = run_filter(source(case_2()), api)

        assert result.outcome == "agent"
        assert result.reason == ""
        assert result.candidate_case_ids == (case_id,)
        assert decision_calls(requests, result.inbound_item_id) == []
        saved = stored(client, result.inbound_item_id)
        assert saved["classification"] is None
        assert saved["case_id"] is None
        assert str(result.inbound_item_id) in new_ids(client)

    def test_a1_new_company_in_an_old_thread_is_left_to_the_agent(
        self, api: IntakeApiClient, session: Session, requests: list[httpx.Request]
    ) -> None:
        case_id = add_case(session, outbox_id=REQUEST_ID)

        [result] = run_filter(source(case_10()), api)

        assert result.outcome == "agent"
        assert result.candidate_case_ids == (case_id,)
        assert decision_calls(requests, result.inbound_item_id) == []

    def test_a1_candidates_keep_the_api_order(
        self, api: IntakeApiClient, client: TestClient, session: Session
    ) -> None:
        older = add_case(session, age_days=5)
        newer = add_case(session, age_days=1, company="Queens Auto Repair LLC")
        closed = add_case(session, age_days=0, status="closed", company="Old Deal Inc")

        [result] = run_filter(source(case_2()), api)

        listed = client.get(f"/inbound/{result.inbound_item_id}/candidates").json()
        assert result.candidate_case_ids == tuple(uuid.UUID(c["case_id"]) for c in listed)
        assert set(result.candidate_case_ids) == {older, newer, closed}

    def test_a1_n5_mailing_list_in_a_case_thread_goes_to_the_agent(
        self, api: IntakeApiClient, session: Session, requests: list[httpx.Request]
    ) -> None:
        case_id = add_case(session)
        newsletter = email(
            ("List-Unsubscribe", "<mailto:u@x.example>"), references=(SUBMISSION_ID,)
        )

        [result] = run_filter(source(newsletter), api)

        assert result.outcome == "agent"
        assert result.candidate_case_ids == (case_id,)
        assert decision_calls(requests, result.inbound_item_id) == []

    def test_a1_n5_mailing_list_without_a_case_is_noise(
        self, api: IntakeApiClient, requests: list[httpx.Request]
    ) -> None:
        newsletter = email(("List-Id", "<news.vendor.example>"), ("Precedence", "bulk"))

        [result] = run_filter(source(newsletter), api)

        assert result.outcome == "noise"
        assert result.reason == "List-Id: <news.vendor.example>; Precedence: bulk"
        [decision] = decision_calls(requests, result.inbound_item_id)
        assert decision["case_id"] is None

    def test_a1_n3_robot_statement_with_auto_headers_goes_to_the_agent(
        self, api: IntakeApiClient, session: Session, requests: list[httpx.Request]
    ) -> None:
        add_case(session)
        statement = Attachment(filename="stmt.pdf", content_type="application/pdf", content=PDF)
        robot = email(
            ("Auto-Submitted", "auto-generated"),
            ("Precedence", "bulk"),
            attachments=(statement,),
            references=(SUBMISSION_ID,),
        )

        [result] = run_filter(source(robot), api)

        assert result.outcome == "agent"
        assert decision_calls(requests, result.inbound_item_id) == []

    def test_a1_n4_bounce_goes_to_the_agent(
        self, api: IntakeApiClient, requests: list[httpx.Request]
    ) -> None:
        bounce = email(
            ("Auto-Submitted", "auto-replied"),
            ("Content-Type", 'multipart/report; report-type=delivery-status; boundary="b"'),
            in_reply_to=REQUEST_ID,
        )

        [result] = run_filter(source(bounce), api)

        assert result.outcome == "agent"
        assert decision_calls(requests, result.inbound_item_id) == []

    def test_a1_n6_out_of_office_subject_alone_goes_to_the_agent(
        self, api: IntakeApiClient
    ) -> None:
        away = email(subject="Out of office", body="I am away until Monday.")

        [result] = run_filter(source(away), api)

        assert result.outcome == "agent"

    # The contract's example: emails 1, 8, 2 in this order, then all of them again.
    def test_f4_z1_a1_story_of_cases_1_8_2(
        self, api: IntakeApiClient, client: TestClient, session: Session
    ) -> None:
        [first] = run_filter(source(case_1()), api)
        assert (first.outcome, first.candidate_case_ids) == ("agent", ())
        case_id = add_case(session, outbox_id=REQUEST_ID)
        session.execute(
            update(InboundItemRecord)
            .where(InboundItemRecord.id == first.inbound_item_id)
            .values(classification="new_application", case_id=case_id)
        )
        session.flush()

        auto_reply, reply = run_filter(source(case_8(), case_2()), api)

        assert (auto_reply.outcome, auto_reply.reason) == ("noise", CASE_8_REASON)
        assert stored(client, auto_reply.inbound_item_id)["case_id"] == str(case_id)
        assert (reply.outcome, reply.candidate_case_ids) == ("agent", (case_id,))

        set_decision(session, reply.inbound_item_id, "reply")
        again = run_filter(source(case_1(), case_8(), case_2()), api)
        assert [r.outcome for r in again] == ["duplicate", "duplicate", "duplicate"]
        assert [r.inbound_item_id for r in again] == [
            first.inbound_item_id,
            auto_reply.inbound_item_id,
            reply.inbound_item_id,
        ]

    # P1
    def test_p1_no_network_and_no_other_http_client(
        self, api: IntakeApiClient, filter_client: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def no_connect(*args: object, **kwargs: object) -> None:
            raise AssertionError("the filter opened a network connection")

        original_send = httpx.Client.send

        def only_our_client(
            self: httpx.Client, request: httpx.Request, **kw: Any
        ) -> httpx.Response:
            if self is not filter_client:
                raise AssertionError(f"request through another client: {request.url}")
            return original_send(self, request, **kw)

        async def no_async(*args: object, **kwargs: object) -> httpx.Response:
            raise AssertionError("the filter used an async HTTP client")

        monkeypatch.setattr(socket.socket, "connect", no_connect)
        monkeypatch.setattr(socket, "create_connection", no_connect)
        monkeypatch.setattr(httpx.Client, "send", only_our_client)
        monkeypatch.setattr(httpx.AsyncClient, "send", no_async)

        results = run_filter(source(case_1(), case_8(), case_2()), api)

        assert [r.outcome for r in results] == ["agent", "noise", "agent"]

    # P2
    def test_p2_logs_hold_no_email_text_or_header_values(
        self,
        api: IntakeApiClient,
        session: Session,
        caplog: pytest.LogCaptureFixture,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        add_case(session, outbox_id=REQUEST_ID)
        caplog.set_level(logging.DEBUG)

        run_filter(source(case_1(), case_8(), case_2()), api)

        captured = capsys.readouterr()
        logged = "\n".join([caplog.text, captured.out, captured.err])
        secrets = [
            "Out of office",
            "out of the office",
            "processing@summitbridgefunding.example",
            "mike@summitbridgefunding.example",
            "auto-replied",
            "X-Autoreply: yes",
            "Marbleton Deli Corp",
            "New Submission",
            CASE_8_REASON,
        ]
        for secret in secrets:
            assert secret not in logged, secret
        for record in caplog.records:
            assert "Out of office" not in repr(record.__dict__)
            assert "auto-replied" not in repr(record.__dict__)


# --- F3 without a database: 409/422 reject one email, any other non-2xx stops the run ----


def mock_api(handler: Any) -> IntakeApiClient:
    return IntakeApiClient(
        httpx.Client(transport=httpx.MockTransport(handler), base_url="http://api.test")
    )


@pytest.mark.parametrize("status", [400, 404, 500, 503])
def test_f3_non_2xx_on_store_raises_and_stops(status: int) -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(body_of(request)["external_id"])
        return httpx.Response(status, json={"detail": "nope"})

    items = [email(message_id="<one@x.example>"), email(message_id="<two@x.example>")]

    with pytest.raises(IntakeApiError) as raised:
        run_filter(source(*items), mock_api(handler))

    assert seen == ["<one@x.example>"]
    for part in ("POST", "/inbound", str(status), "<one@x.example>"):
        assert part in str(raised.value)


def test_f3_error_on_a_later_call_for_an_email_stops_the_run() -> None:
    first_id = uuid.uuid4()
    stored_ids: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/inbound":
            stored_ids.append(body_of(request)["external_id"])
            return httpx.Response(201, json={"id": str(first_id), "duplicate": False})
        if request.url.path == f"/inbound/{first_id}/candidates":
            return httpx.Response(500, json={"detail": "database error"})
        raise AssertionError(f"unexpected call {request.method} {request.url.path}")

    items = [email(message_id="<one@x.example>"), email(message_id="<two@x.example>")]

    with pytest.raises(IntakeApiError) as raised:
        run_filter(source(*items), mock_api(handler))

    assert stored_ids == ["<one@x.example>"]
    for part in ("GET", f"/inbound/{first_id}/candidates", "500", "<one@x.example>"):
        assert part in str(raised.value)


@pytest.mark.parametrize("status", [409, 422])
def test_f3_409_or_422_on_store_rejects_only_that_email(status: int) -> None:
    seen: list[str] = []
    second_id = uuid.uuid4()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/inbound":
            seen.append(body_of(request)["external_id"])
            if len(seen) == 1:
                return httpx.Response(status, json={"detail": "nope"})
            return httpx.Response(201, json={"id": str(second_id), "duplicate": False})
        if request.url.path == f"/inbound/{second_id}/candidates":
            return httpx.Response(200, json=[])
        raise AssertionError(f"unexpected call {request.method} {request.url.path}")

    items = [email(message_id="<one@x.example>"), email(message_id="<two@x.example>")]

    results = run_filter(source(*items), mock_api(handler))

    assert seen == ["<one@x.example>", "<two@x.example>"]
    assert [(r.external_id, r.outcome, r.inbound_item_id, r.reason) for r in results] == [
        ("<one@x.example>", "rejected", None, f"api_rejected_{status}"),
        ("<two@x.example>", "agent", second_id, ""),
    ]


def test_f3_409_on_recording_noise_rejects_only_that_email() -> None:
    item_id = uuid.uuid4()
    next_id = uuid.uuid4()
    ids = {"<away@x.example>": item_id, "<next@x.example>": next_id}
    stored_ids: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "POST" and path == "/inbound":
            external_id = body_of(request)["external_id"]
            stored_ids.append(external_id)
            return httpx.Response(201, json={"id": str(ids[external_id]), "duplicate": False})
        if path in (f"/inbound/{item_id}/candidates", f"/inbound/{next_id}/candidates"):
            return httpx.Response(200, json=[])
        if path == f"/inbound/{item_id}/decision":
            return httpx.Response(409, json={"detail": "inbound item already has another decision"})
        raise AssertionError(f"unexpected call {request.method} {path}")

    noise = email(("X-Autoreply", "yes"), message_id="<away@x.example>")

    results = run_filter(source(noise, email(message_id="<next@x.example>")), mock_api(handler))

    assert stored_ids == ["<away@x.example>", "<next@x.example>"]
    assert [(r.external_id, r.outcome, r.inbound_item_id, r.reason) for r in results] == [
        ("<away@x.example>", "rejected", None, "api_rejected_409"),
        ("<next@x.example>", "agent", next_id, ""),
    ]
