"""Acceptance tests: recording a decision on an inbound email, `POST /inbound/{id}/decision`.

Each test names the rule of the step's contract it checks (R, L, N, Z, F, D, S) in its name or
docstring. Everything goes through the HTTP API; cases are seeded in the database because the
API has no route that creates one directly.
"""

import logging
import threading
import time
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from httpx import Response
from sqlalchemy import Engine, delete, func, select, text
from sqlalchemy.orm import Session

import factories
from factories import (
    api_settings,
    assert_invalid,
    attachment,
    bearer,
    company_case,
    seed_document,
)
from mca_intake.api.app import create_app
from mca_intake.config import get_settings
from mca_intake.db.models import (
    Case,
    CaseFlag,
    CaseThread,
    Document,
    Event,
    InboundAttachment,
    InboundItemRecord,
)
from mca_intake.db.session import get_engine
from mca_intake.domain import Role

pytestmark = pytest.mark.db

THREAD = "<CAJ7kd9Xq3vR8nT2wL5pY1mK6hF4sD9gB3cZ7xA0eJ2uN8rQ5M4rT@mail.gmail.com>"
SHA_A = "a" * 64
SHA_B = "b" * 64
SHA_C = "c" * 64
DECISION_EVENTS = ("case_linked", "case_created", "noise_received", "flag_raised")


# --- helpers -------------------------------------------------------------------------------


def post_thread_email(client: TestClient, **overrides: Any) -> str:
    """A submission in THREAD with two PDFs, stored through the API; returns its id."""
    body: dict[str, Any] = {
        "thread_key": THREAD,
        "subject": "Marbleton Deli Corp / New Submission",
        "body": "Please see attached.",
        "attachments": [attachment("App.pdf", SHA_A), attachment("Oct.pdf", SHA_B)],
    }
    body.update(overrides)
    return factories.post_email(client, **body)


AS_ROLE = "as_role"
"""The key in a decision built here that names the role whose API key sends it.

It is taken out of the body before the request: the author of a decision is the role of the
key, never a field of the body.
"""


def keyed(body: dict[str, Any]) -> tuple[dict[str, str], dict[str, Any]]:
    """The headers and the body of a decision built here: its `as_role` becomes the key."""
    sent = dict(body)
    role = Role(sent.pop(AS_ROLE, Role.HUMAN))
    return bearer(role), sent


def decide(client: TestClient, item_id: str, **body: Any) -> Response:
    headers, sent = keyed(body)
    response: Response = client.post(f"/inbound/{item_id}/decision", json=sent, headers=headers)
    return response


def link(case_id: str, **extra: Any) -> dict[str, Any]:
    return {"kind": "link", AS_ROLE: "human", "case_id": case_id, **extra}


def new_case(company: str = "Marbleton Deli Corp", **extra: Any) -> dict[str, Any]:
    return {"kind": "new_case", AS_ROLE: "human", "company": company, **extra}


def noise(**extra: Any) -> dict[str, Any]:
    return {"kind": "noise", AS_ROLE: "filter", **extra}


def flag(**extra: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "kind": "flag",
        AS_ROLE: "agent",
        "flag_kind": "company_mismatch",
        "classification": "reply",
    }
    body.update(extra)
    return body


def item_record(session: Session, item_id: str) -> InboundItemRecord:
    session.expire_all()
    record = session.get(InboundItemRecord, uuid.UUID(item_id))
    assert record is not None
    return record


def case(session: Session, case_id: str) -> Case:
    session.expire_all()
    record = session.get(Case, uuid.UUID(case_id))
    assert record is not None
    return record


def documents(session: Session, case_id: str) -> list[Document]:
    session.expire_all()
    return list(session.scalars(select(Document).where(Document.case_id == uuid.UUID(case_id))))


def threads(session: Session, case_id: str) -> list[tuple[str, str]]:
    session.expire_all()
    rows = session.execute(
        select(CaseThread.source, CaseThread.thread_key).where(
            CaseThread.case_id == uuid.UUID(case_id)
        )
    ).all()
    return [(row.source, row.thread_key) for row in rows]


def decision_events(session: Session, item_id: str | None = None) -> list[Event]:
    session.expire_all()
    query = select(Event).where(Event.type.in_(DECISION_EVENTS)).order_by(Event.id)
    if item_id is not None:
        query = query.where(Event.payload["inbound_item_id"].astext == item_id)
    return list(session.scalars(query))


def flags(session: Session) -> list[CaseFlag]:
    session.expire_all()
    return list(session.scalars(select(CaseFlag).order_by(CaseFlag.created_at, CaseFlag.id)))


def snapshot(session: Session) -> dict[str, Any]:
    """Everything a decision may change, to show that a refused call changed nothing."""
    session.expire_all()
    counts = {
        model.__tablename__: session.execute(select(func.count()).select_from(model)).scalar_one()
        for model in (Case, CaseThread, CaseFlag, Document, Event, InboundItemRecord)
    }
    items = session.execute(
        select(
            InboundItemRecord.id,
            InboundItemRecord.classification,
            InboundItemRecord.case_id,
            InboundItemRecord.decision,
            InboundItemRecord.decision_case_id,
            InboundItemRecord.decision_flag_id,
        ).order_by(InboundItemRecord.id)
    ).all()
    cases = session.execute(select(Case.id, Case.status).order_by(Case.id)).all()
    return {
        "counts": counts,
        "items": [tuple(r) for r in items],
        "cases": [tuple(r) for r in cases],
    }


def assert_error(response: Response, status: int, detail: str) -> None:
    assert response.status_code == status, response.text
    assert response.json() == {"detail": detail}


# --- input: rules R1-R6 and the request fields ---------------------------------------------


class TestInputRules:
    def test_r1_link_without_case_id_is_422(self, client: TestClient, session: Session) -> None:
        item_id = post_thread_email(client)
        before = snapshot(session)
        assert_invalid(decide(client, item_id, kind="link", as_role="human"))
        assert_invalid(decide(client, item_id, kind="link", as_role="human", case_id=None))
        assert snapshot(session) == before

    def test_r2_new_case_without_company_is_422(self, client: TestClient) -> None:
        item_id = post_thread_email(client)
        assert_invalid(decide(client, item_id, kind="new_case", as_role="human"))
        assert_invalid(decide(client, item_id, kind="new_case", as_role="human", company=None))

    def test_r2_new_case_with_case_id_is_422(self, client: TestClient, session: Session) -> None:
        case_id = company_case(session)
        item_id = post_thread_email(client)
        assert_invalid(decide(client, item_id, **new_case(case_id=case_id)))

    def test_r3_flag_without_flag_kind_is_422(self, client: TestClient) -> None:
        item_id = post_thread_email(client)
        body = flag()
        del body["flag_kind"]
        assert_invalid(decide(client, item_id, **body))

    def test_r3_flag_without_classification_is_422(self, client: TestClient) -> None:
        item_id = post_thread_email(client)
        body = flag()
        del body["classification"]
        assert_invalid(decide(client, item_id, **body))

    @pytest.mark.parametrize("kind", ["link", "noise", "flag"])
    def test_r4_previous_case_id_outside_new_case_is_422(
        self, client: TestClient, session: Session, kind: str
    ) -> None:
        case_id = company_case(session)
        previous = company_case(session)
        item_id = post_thread_email(client)
        body = {"link": link(case_id), "noise": noise(), "flag": flag()}[kind]
        assert_invalid(decide(client, item_id, **body, previous_case_id=previous))

    @pytest.mark.parametrize("kind", ["link", "new_case", "noise"])
    @pytest.mark.parametrize(
        "field", [("flag_kind", "company_mismatch"), ("classification", "reply")]
    )
    def test_r4_flag_fields_outside_flag_are_422(
        self, client: TestClient, session: Session, kind: str, field: tuple[str, str]
    ) -> None:
        case_id = company_case(session)
        item_id = post_thread_email(client)
        body = {"link": link(case_id), "new_case": new_case(), "noise": noise()}[kind]
        assert_invalid(decide(client, item_id, **body, **{field[0]: field[1]}))

    @pytest.mark.parametrize("kind", ["link", "new_case"])
    @pytest.mark.parametrize("confidence", [None, 0.79, 0.0])
    def test_r5_agent_link_or_new_case_needs_confidence_at_least_0_8(
        self, client: TestClient, session: Session, kind: str, confidence: float | None
    ) -> None:
        case_id = company_case(session)
        item_id = post_thread_email(client)
        body = link(case_id) if kind == "link" else new_case()
        body[AS_ROLE] = "agent"
        if confidence is not None:
            body["confidence"] = confidence
        before = snapshot(session)
        # The agent's key carries the threshold: the service refuses it with its own text.
        response = decide(client, item_id, **body)
        assert_error(response, 422, f"an agent's {kind} needs confidence >= 0.8")
        assert snapshot(session) == before

    def test_r5_agent_link_with_confidence_0_8_is_accepted(
        self, client: TestClient, session: Session
    ) -> None:
        case_id = company_case(session)
        item_id = post_thread_email(client)
        response = decide(client, item_id, **link(case_id, as_role="agent", confidence=0.8))
        assert response.status_code == 201, response.text

    def test_r5_agent_new_case_with_confidence_0_8_is_accepted(self, client: TestClient) -> None:
        item_id = post_thread_email(client)
        response = decide(client, item_id, **new_case(as_role="agent", confidence=0.8))
        assert response.status_code == 201, response.text

    def test_r5_agent_noise_and_flag_need_no_confidence(self, client: TestClient) -> None:
        """The threshold applies only to `link` and `new_case`."""
        noise_item = post_thread_email(client)
        flag_item = post_thread_email(client)
        assert decide(client, noise_item, **noise(as_role="agent")).status_code == 201
        assert decide(client, flag_item, **flag(confidence=0.3)).status_code == 201

    # The filter's key may not record a link at all (403), so only the human is left here.
    @pytest.mark.parametrize("decided_by", ["human"])
    def test_r5_threshold_does_not_apply_to_human_or_filter(
        self, client: TestClient, session: Session, decided_by: str
    ) -> None:
        case_id = company_case(session)
        item_id = post_thread_email(client)
        response = decide(client, item_id, **link(case_id, as_role=decided_by))
        assert response.status_code == 201, response.text

    def test_r6_item_id_that_is_not_a_uuid_is_422(
        self, client: TestClient, session: Session
    ) -> None:
        case_id = company_case(session)
        headers, body = keyed(link(case_id))
        assert_invalid(client.post("/inbound/not-a-uuid/decision", json=body, headers=headers))

    @pytest.mark.parametrize(
        "change",
        [
            {"kind": "approve"},
            {"decided_by": "robot"},
            {"reason": "x" * 2001},
            {"confidence": 1.01},
            {"confidence": -0.01},
            {"case_id": "not-a-uuid"},
            {"unexpected": "field"},
        ],
    )
    def test_request_field_out_of_contract_is_422(
        self, client: TestClient, session: Session, change: dict[str, Any]
    ) -> None:
        case_id = company_case(session)
        item_id = post_thread_email(client)
        assert_invalid(decide(client, item_id, **{**link(case_id), **change}))

    @pytest.mark.parametrize("company", ["", "x" * 256])
    def test_company_length_out_of_contract_is_422(self, client: TestClient, company: str) -> None:
        item_id = post_thread_email(client)
        assert_invalid(decide(client, item_id, **new_case(company=company)))

    @pytest.mark.parametrize(
        "change",
        [
            {"flag_kind": ""},
            {"flag_kind": "x" * 51},
            {"classification": "noise"},
            {"previous_case_id": "not-a-uuid"},
        ],
    )
    def test_flag_field_out_of_contract_is_422(
        self, client: TestClient, change: dict[str, Any]
    ) -> None:
        item_id = post_thread_email(client)
        if "previous_case_id" in change:
            assert_invalid(decide(client, item_id, **new_case(**change)))
        else:
            assert_invalid(decide(client, item_id, **flag(**change)))

    def test_reason_of_2000_characters_and_confidence_bounds_are_accepted(
        self, client: TestClient, session: Session
    ) -> None:
        case_id = company_case(session)
        first = post_thread_email(client)
        second = post_thread_email(client)
        response = decide(client, first, **link(case_id, reason="x" * 2000, confidence=1))
        assert response.status_code == 201, response.text
        assert decide(client, second, **noise(confidence=0)).status_code == 201

    def test_input_is_checked_before_the_email_is_looked_up(self, client: TestClient) -> None:
        """A bad body for an unknown email is 422, not 404: input comes first."""
        assert_invalid(decide(client, str(uuid.uuid4()), kind="link", as_role="human"))


# --- order of checks: R7-R10 ---------------------------------------------------------------


class TestCheckOrder:
    def test_r7_unknown_email_is_404(self, client: TestClient, session: Session) -> None:
        case_id = company_case(session)
        before = snapshot(session)
        assert_error(
            decide(client, str(uuid.uuid4()), **link(case_id)), 404, "inbound item not found"
        )
        assert snapshot(session) == before

    def test_r7_unknown_email_comes_before_unknown_case(self, client: TestClient) -> None:
        response = decide(client, str(uuid.uuid4()), **link(str(uuid.uuid4())))
        assert_error(response, 404, "inbound item not found")

    @pytest.mark.parametrize("kind", ["link", "noise", "flag"])
    def test_r8_unknown_case_id_is_404(
        self, client: TestClient, session: Session, kind: str
    ) -> None:
        item_id = post_thread_email(client)
        missing = str(uuid.uuid4())
        body = {"link": link(missing), "noise": noise(case_id=missing), "flag": flag()}[kind]
        if kind == "flag":
            body["case_id"] = missing
        before = snapshot(session)
        assert_error(decide(client, item_id, **body), 404, "case not found")
        assert snapshot(session) == before

    def test_r8_unknown_previous_case_id_is_404(self, client: TestClient, session: Session) -> None:
        item_id = post_thread_email(client)
        before = snapshot(session)
        response = decide(client, item_id, **new_case(previous_case_id=str(uuid.uuid4())))
        assert_error(response, 404, "case not found")
        assert snapshot(session) == before

    def test_r9_same_link_again_is_200_duplicate_and_changes_nothing(
        self, client: TestClient, session: Session
    ) -> None:
        case_id = company_case(session, status="awaiting_client")
        item_id = post_thread_email(client)
        first = decide(client, item_id, **link(case_id))
        assert first.status_code == 201
        before = snapshot(session)

        second = decide(
            client, item_id, **link(case_id, reason="again", as_role="agent", confidence=0.9)
        )

        assert second.status_code == 200, second.text
        assert second.json() == {**first.json(), "duplicate": True}
        assert snapshot(session) == before

    def test_r9_same_new_case_again_returns_the_created_case(
        self, client: TestClient, session: Session
    ) -> None:
        """For `new_case` the same kind is the same decision, whatever the company."""
        item_id = post_thread_email(client)
        first = decide(client, item_id, **new_case())
        assert first.status_code == 201
        before = snapshot(session)

        second = decide(client, item_id, **new_case(company="Another Name LLC"))

        assert second.status_code == 200, second.text
        assert second.json() == {**first.json(), "duplicate": True}
        assert snapshot(session) == before

    def test_r9_same_noise_again_is_200_duplicate(
        self, client: TestClient, session: Session
    ) -> None:
        case_id = company_case(session)
        item_id = post_thread_email(client)
        first = decide(client, item_id, **noise(case_id=case_id))
        before = snapshot(session)
        second = decide(client, item_id, **noise(case_id=case_id))
        assert second.status_code == 200, second.text
        assert second.json() == {**first.json(), "duplicate": True}
        assert snapshot(session) == before

    def test_r9_same_flag_again_is_200_duplicate_with_the_same_flag(
        self, client: TestClient, session: Session
    ) -> None:
        item_id = post_thread_email(client)
        first = decide(client, item_id, **flag())
        assert first.status_code == 201
        before = snapshot(session)
        second = decide(client, item_id, **flag())
        assert second.status_code == 200, second.text
        assert second.json() == {**first.json(), "duplicate": True}
        assert snapshot(session) == before

    @pytest.mark.parametrize("other", ["link_other_case", "new_case", "noise", "flag"])
    def test_r9_another_decision_is_409(
        self, client: TestClient, session: Session, other: str
    ) -> None:
        case_id = company_case(session)
        other_case = company_case(session)
        item_id = post_thread_email(client)
        assert decide(client, item_id, **link(case_id)).status_code == 201
        before = snapshot(session)
        body = {
            "link_other_case": link(other_case),
            "new_case": new_case(),
            "noise": noise(case_id=case_id),
            "flag": flag(),
        }[other]
        assert_error(
            decide(client, item_id, **body), 409, "inbound item already has another decision"
        )
        assert snapshot(session) == before

    def test_r9_noise_with_another_case_is_another_decision(
        self, client: TestClient, session: Session
    ) -> None:
        case_id = company_case(session)
        item_id = post_thread_email(client)
        assert decide(client, item_id, **noise()).status_code == 201
        response = decide(client, item_id, **noise(case_id=case_id))
        assert_error(response, 409, "inbound item already has another decision")

    def test_r9_is_checked_before_r10(self, client: TestClient, session: Session) -> None:
        """A decided email is 409 "another decision" even when the new case is closed."""
        open_case = company_case(session)
        closed = company_case(session, status="closed")
        item_id = post_thread_email(client)
        assert decide(client, item_id, **link(open_case)).status_code == 201
        response = decide(client, item_id, **link(closed))
        assert_error(response, 409, "inbound item already has another decision")

    @pytest.mark.parametrize("status", ["complete", "closed"])
    def test_r10_link_into_a_closed_case_is_409(
        self, client: TestClient, session: Session, status: str
    ) -> None:
        case_id = company_case(session, status=status)
        item_id = post_thread_email(client)
        before = snapshot(session)
        assert_error(decide(client, item_id, **link(case_id)), 409, "case is closed")
        assert snapshot(session) == before

    @pytest.mark.parametrize("status", ["complete", "closed"])
    def test_r10_noise_and_flag_with_a_closed_case_are_allowed(
        self, client: TestClient, session: Session, status: str
    ) -> None:
        case_id = company_case(session, status=status)
        noise_item = post_thread_email(client)
        flag_item = post_thread_email(client)
        assert decide(client, noise_item, **noise(case_id=case_id)).status_code == 201
        assert decide(client, flag_item, **flag(case_id=case_id)).status_code == 201

    def test_r10_new_case_with_a_closed_previous_case_is_allowed(
        self, client: TestClient, session: Session
    ) -> None:
        previous = company_case(session, status="closed")
        item_id = post_thread_email(client)
        response = decide(client, item_id, **new_case(previous_case_id=previous))
        assert response.status_code == 201, response.text


# --- link: L1-L5 and D1 --------------------------------------------------------------------


class TestLink:
    def test_response_of_link(self, client: TestClient, session: Session) -> None:
        case_id = company_case(session)
        item_id = post_thread_email(client)
        response = decide(client, item_id, **link(case_id))
        assert response.status_code == 201
        assert response.json() == {
            "inbound_item_id": item_id,
            "kind": "link",
            "classification": "reply",
            "case_id": case_id,
            "flag_id": None,
            "duplicate": False,
        }

    def test_l1_email_joins_the_case_as_a_reply(self, client: TestClient, session: Session) -> None:
        case_id = company_case(session)
        item_id = post_thread_email(client)
        decide(client, item_id, **link(case_id))
        record = item_record(session, item_id)
        assert str(record.case_id) == case_id
        assert record.classification == "reply"

    def test_l2_thread_of_the_email_is_added_to_the_case(
        self, client: TestClient, session: Session
    ) -> None:
        case_id = company_case(session, thread_key="<older@x>")
        item_id = post_thread_email(client, thread_key=THREAD)
        decide(client, item_id, **link(case_id))
        assert sorted(threads(session, case_id)) == [("folder", THREAD), ("folder", "<older@x>")]

    def test_l2_thread_already_in_the_case_is_not_added_again(
        self, client: TestClient, session: Session
    ) -> None:
        case_id = company_case(session, thread_key=THREAD)
        item_id = post_thread_email(client, thread_key=THREAD)
        assert decide(client, item_id, **link(case_id)).status_code == 201
        assert threads(session, case_id) == [("folder", THREAD)]

    def test_l2_same_thread_key_from_another_source_is_another_thread(
        self, client: TestClient, session: Session
    ) -> None:
        case_id = company_case(session, thread_key=THREAD, source="gmail")
        item_id = post_thread_email(client, source="folder", thread_key=THREAD)
        decide(client, item_id, **link(case_id))
        assert sorted(threads(session, case_id)) == [("folder", THREAD), ("gmail", THREAD)]

    def test_l2_email_without_thread_key_adds_no_thread(
        self, client: TestClient, session: Session
    ) -> None:
        case_id = company_case(session)
        item_id = post_thread_email(client, thread_key=None)
        assert decide(client, item_id, **link(case_id)).status_code == 201
        assert threads(session, case_id) == []

    def test_l3_d1_attachments_become_documents_of_the_case(
        self, client: TestClient, session: Session
    ) -> None:
        case_id = company_case(session)
        item_id = post_thread_email(client)
        decide(client, item_id, **link(case_id))
        docs = documents(session, case_id)
        assert sorted(
            (
                str(d.inbound_item_id),
                d.filename,
                d.content_type,
                d.sha256,
                d.storage_uri,
                d.doc_type,
                d.extracted,
            )
            for d in docs
        ) == [
            (item_id, "App.pdf", "application/pdf", SHA_A, None, None, None),
            (item_id, "Oct.pdf", "application/pdf", SHA_B, None, None, None),
        ]

    def test_d1_file_already_in_the_case_is_not_added_again(
        self, client: TestClient, session: Session
    ) -> None:
        case_id = company_case(session)
        seed_document(session, case_id, sha256=SHA_A, filename="App_first.pdf")
        item_id = post_thread_email(
            client, attachments=[attachment("App_again.pdf", SHA_A), attachment("Nov.pdf", SHA_C)]
        )
        response = decide(client, item_id, **link(case_id))
        assert response.status_code == 201, response.text
        assert sorted((d.filename, d.sha256) for d in documents(session, case_id)) == [
            ("App_first.pdf", SHA_A),
            ("Nov.pdf", SHA_C),
        ]

    def test_d1_same_file_twice_in_one_email_gives_one_document(
        self, client: TestClient, session: Session
    ) -> None:
        """Attachments are taken in order, so the first of two equal files is kept."""
        case_id = company_case(session)
        item_id = post_thread_email(
            client, attachments=[attachment("first.pdf", SHA_A), attachment("second.pdf", SHA_A)]
        )
        response = decide(client, item_id, **link(case_id))
        assert response.status_code == 201, response.text
        assert [(d.filename, d.sha256) for d in documents(session, case_id)] == [
            ("first.pdf", SHA_A)
        ]

    def test_d1_same_file_in_another_case_is_a_document_there_too(
        self, client: TestClient, session: Session
    ) -> None:
        first_case = company_case(session)
        second_case = company_case(session)
        seed_document(session, first_case, sha256=SHA_A, filename="old.pdf")
        item_id = post_thread_email(client, attachments=[attachment("App.pdf", SHA_A)])
        decide(client, item_id, **link(second_case))
        assert [d.sha256 for d in documents(session, second_case)] == [SHA_A]

    def test_d1_email_without_attachments_adds_no_documents(
        self, client: TestClient, session: Session
    ) -> None:
        case_id = company_case(session)
        item_id = post_thread_email(client, attachments=[])
        assert decide(client, item_id, **link(case_id)).status_code == 201
        assert documents(session, case_id) == []

    def test_l4_awaiting_client_case_goes_back_to_in_progress(
        self, client: TestClient, session: Session
    ) -> None:
        case_id = company_case(session, status="awaiting_client")
        item_id = post_thread_email(client)
        decide(client, item_id, **link(case_id))
        assert case(session, case_id).status == "in_progress"

    @pytest.mark.parametrize("status", ["new", "in_progress", "needs_review"])
    def test_l4_other_open_statuses_do_not_change(
        self, client: TestClient, session: Session, status: str
    ) -> None:
        case_id = company_case(session, status=status)
        item_id = post_thread_email(client)
        assert decide(client, item_id, **link(case_id)).status_code == 201
        assert case(session, case_id).status == status

    def test_l5_case_linked_event(self, client: TestClient, session: Session) -> None:
        case_id = company_case(session)
        item_id = post_thread_email(client)
        decide(
            client,
            item_id,
            **link(case_id, as_role="agent", confidence=0.93, reason="same company"),
        )
        [event] = decision_events(session)
        assert event.type == "case_linked"
        assert str(event.case_id) == case_id
        assert event.payload["inbound_item_id"] == item_id
        assert event.payload["decided_by"] == "agent"
        assert event.payload["confidence"] == pytest.approx(0.93)
        assert event.payload["reason"] == "same company"


# --- new_case: N1-N5 -----------------------------------------------------------------------


class TestNewCase:
    def test_response_of_new_case(self, client: TestClient, session: Session) -> None:
        item_id = post_thread_email(client)
        response = decide(client, item_id, **new_case())
        assert response.status_code == 201
        body = response.json()
        created = body.pop("case_id")
        assert uuid.UUID(created)
        assert body == {
            "inbound_item_id": item_id,
            "kind": "new_case",
            "classification": "new_application",
            "flag_id": None,
            "duplicate": False,
        }

    def test_n1_new_case_takes_its_fields_from_the_email(
        self, client: TestClient, session: Session
    ) -> None:
        item_id = post_thread_email(client, source="gmail", sender="anna@broker.example")
        company = "  marbleton DELI corp.  "
        created = decide(client, item_id, **new_case(company=company)).json()["case_id"]
        record = case(session, created)
        assert record.status == "in_progress"
        assert record.source == "gmail"
        assert record.sender == "anna@broker.example"
        assert record.thread_key == THREAD
        assert record.company_name == company

    def test_n2_thread_of_the_email_belongs_to_the_new_case(
        self, client: TestClient, session: Session
    ) -> None:
        item_id = post_thread_email(client, thread_key=THREAD)
        created = decide(client, item_id, **new_case()).json()["case_id"]
        assert threads(session, created) == [("folder", THREAD)]

    def test_n2_email_without_thread_key_gives_no_thread(
        self, client: TestClient, session: Session
    ) -> None:
        item_id = post_thread_email(client, thread_key=None)
        created = decide(client, item_id, **new_case()).json()["case_id"]
        assert threads(session, created) == []
        assert case(session, created).thread_key is None

    def test_n2_thread_of_an_old_case_can_also_belong_to_the_new_one(
        self, client: TestClient, session: Session
    ) -> None:
        """A broker sends a new company into an old thread: both cases keep the thread."""
        old = company_case(session, thread_key=THREAD)
        item_id = post_thread_email(client, thread_key=THREAD)
        created = decide(client, item_id, **new_case(previous_case_id=old)).json()["case_id"]
        assert threads(session, created) == [("folder", THREAD)]
        assert threads(session, old) == [("folder", THREAD)]

    def test_n3_attachments_become_documents_of_the_new_case(
        self, client: TestClient, session: Session
    ) -> None:
        item_id = post_thread_email(client)
        created = decide(client, item_id, **new_case()).json()["case_id"]
        assert sorted(
            (d.filename, d.sha256, str(d.inbound_item_id)) for d in documents(session, created)
        ) == [("App.pdf", SHA_A, item_id), ("Oct.pdf", SHA_B, item_id)]

    def test_n3_files_of_the_previous_case_are_still_documents_of_the_new_one(
        self, client: TestClient, session: Session
    ) -> None:
        old = company_case(session)
        seed_document(session, old, sha256=SHA_A, filename="old.pdf")
        item_id = post_thread_email(client, attachments=[attachment("App.pdf", SHA_A)])
        created = decide(client, item_id, **new_case(previous_case_id=old)).json()["case_id"]
        assert [d.sha256 for d in documents(session, created)] == [SHA_A]
        assert len(documents(session, old)) == 1

    def test_n4_email_joins_the_new_case_as_a_new_application(
        self, client: TestClient, session: Session
    ) -> None:
        item_id = post_thread_email(client)
        created = decide(client, item_id, **new_case()).json()["case_id"]
        record = item_record(session, item_id)
        assert str(record.case_id) == created
        assert record.classification == "new_application"

    def test_n5_case_created_event_with_previous_case(
        self, client: TestClient, session: Session
    ) -> None:
        old = company_case(session)
        item_id = post_thread_email(client)
        created = decide(
            client,
            item_id,
            **new_case(previous_case_id=old, as_role="agent", confidence=0.85, reason="r"),
        ).json()["case_id"]
        [event] = decision_events(session)
        assert event.type == "case_created"
        assert str(event.case_id) == created
        assert event.payload["inbound_item_id"] == item_id
        assert event.payload["previous_case_id"] == old
        assert event.payload["decided_by"] == "agent"
        assert event.payload["confidence"] == pytest.approx(0.85)
        assert event.payload["reason"] == "r"

    def test_n5_case_created_event_without_previous_case(
        self, client: TestClient, session: Session
    ) -> None:
        item_id = post_thread_email(client)
        decide(client, item_id, **new_case())
        [event] = decision_events(session)
        assert "previous_case_id" in event.payload
        assert event.payload["previous_case_id"] is None
        assert event.payload["confidence"] is None
        assert event.payload["reason"] == ""


# --- noise: Z1-Z3 --------------------------------------------------------------------------


class TestNoise:
    def test_response_of_noise_without_case(self, client: TestClient) -> None:
        item_id = post_thread_email(client)
        response = decide(client, item_id, **noise())
        assert response.status_code == 201
        assert response.json() == {
            "inbound_item_id": item_id,
            "kind": "noise",
            "classification": "noise",
            "case_id": None,
            "flag_id": None,
            "duplicate": False,
        }

    def test_z1_noise_with_a_case_is_attached_to_it(
        self, client: TestClient, session: Session
    ) -> None:
        case_id = company_case(session)
        item_id = post_thread_email(client)
        response = decide(client, item_id, **noise(case_id=case_id))
        assert response.json()["case_id"] == case_id
        record = item_record(session, item_id)
        assert record.classification == "noise"
        assert str(record.case_id) == case_id

    def test_z1_noise_without_a_case(self, client: TestClient, session: Session) -> None:
        item_id = post_thread_email(client)
        decide(client, item_id, **noise())
        record = item_record(session, item_id)
        assert record.classification == "noise"
        assert record.case_id is None

    def test_z2_noise_changes_no_status_thread_or_document(
        self, client: TestClient, session: Session
    ) -> None:
        case_id = company_case(session, status="awaiting_client", thread_key="<older@x>")
        item_id = post_thread_email(client, thread_key=THREAD)
        assert decide(client, item_id, **noise(case_id=case_id)).status_code == 201
        assert case(session, case_id).status == "awaiting_client"
        assert threads(session, case_id) == [("folder", "<older@x>")]
        assert documents(session, case_id) == []

    def test_z3_noise_received_event(self, client: TestClient, session: Session) -> None:
        case_id = company_case(session)
        item_id = post_thread_email(client)
        decide(client, item_id, **noise(case_id=case_id, reason="Auto-Submitted header"))
        [event] = decision_events(session)
        assert event.type == "noise_received"
        assert str(event.case_id) == case_id
        assert event.payload["inbound_item_id"] == item_id
        assert event.payload["decided_by"] == "filter"
        assert event.payload["confidence"] is None
        assert event.payload["reason"] == "Auto-Submitted header"

    def test_z3_noise_received_event_without_case(
        self, client: TestClient, session: Session
    ) -> None:
        item_id = post_thread_email(client)
        decide(client, item_id, **noise())
        [event] = decision_events(session)
        assert event.type == "noise_received"
        assert event.case_id is None


# --- flag: F1-F4 ---------------------------------------------------------------------------


class TestFlagDecision:
    def test_response_of_flag(self, client: TestClient, session: Session) -> None:
        case_id = company_case(session)
        item_id = post_thread_email(client)
        response = decide(client, item_id, **flag(case_id=case_id))
        assert response.status_code == 201
        body = response.json()
        [created] = flags(session)
        assert body == {
            "inbound_item_id": item_id,
            "kind": "flag",
            "classification": "reply",
            "case_id": None,
            "flag_id": str(created.id),
            "duplicate": False,
        }

    @pytest.mark.parametrize("classification", ["new_application", "reply"])
    def test_f1_email_stays_out_of_any_case(
        self, client: TestClient, session: Session, classification: str
    ) -> None:
        case_id = company_case(session)
        item_id = post_thread_email(client)
        decide(client, item_id, **flag(case_id=case_id, classification=classification))
        record = item_record(session, item_id)
        assert record.case_id is None
        assert record.classification == classification

    def test_f2_hard_flag_with_the_decision_fields(
        self, client: TestClient, session: Session
    ) -> None:
        case_id = company_case(session)
        item_id = post_thread_email(client)
        decide(
            client,
            item_id,
            **flag(case_id=case_id, as_role="human", reason="company differs"),
        )
        [created] = flags(session)
        assert str(created.case_id) == case_id
        assert str(created.inbound_item_id) == item_id
        assert created.kind == "company_mismatch"
        assert created.severity == "hard"
        assert created.created_by == "human"
        assert created.reason == "company differs"
        assert created.resolved_at is None

    def test_f2_flag_without_a_case(self, client: TestClient, session: Session) -> None:
        item_id = post_thread_email(client)
        decide(client, item_id, **flag())
        [created] = flags(session)
        assert created.case_id is None
        assert str(created.inbound_item_id) == item_id

    def test_f2_f4_open_flag_that_exists_is_hardened_and_reported(
        self, client: TestClient, session: Session
    ) -> None:
        """F2, F4: a flag decision hardens an open flag of the same kind and reports it once."""
        case_id = company_case(session)
        item_id = post_thread_email(client)
        existing = client.post(
            "/flags",
            json={
                "case_id": case_id,
                "inbound_item_id": item_id,
                "kind": "company_mismatch",
                "severity": "soft",
                "reason": "first",
            },
            headers=bearer(Role.AGENT),
        ).json()
        events_before = len(decision_events(session))

        response = decide(client, item_id, **flag(case_id=case_id, confidence=0.6, reason="second"))

        assert response.status_code == 201, response.text
        assert response.json()["flag_id"] == existing["id"]
        [only] = flags(session)
        assert str(only.id) == existing["id"]
        assert only.severity == "hard"
        events = decision_events(session)
        assert len(events) == events_before + 1
        event = events[-1]
        assert event.type == "flag_raised"
        assert str(event.case_id) == case_id
        assert event.payload["flag_id"] == existing["id"]
        assert event.payload["inbound_item_id"] == item_id
        assert event.payload["kind"] == "company_mismatch"
        assert event.payload["decided_by"] == "agent"
        assert event.payload["confidence"] == pytest.approx(0.6)
        assert event.payload["reason"] == "second"

    def test_f4_repeated_flag_decision_on_a_found_flag_writes_nothing(
        self, client: TestClient, session: Session
    ) -> None:
        """F4, R9: the repeat of a decision that hardened a found flag is a duplicate."""
        case_id = company_case(session)
        item_id = post_thread_email(client)
        client.post(
            "/flags",
            json={
                "case_id": case_id,
                "inbound_item_id": item_id,
                "kind": "company_mismatch",
                "severity": "soft",
            },
            headers=bearer(Role.AGENT),
        )
        first = decide(client, item_id, **flag(case_id=case_id))
        assert first.status_code == 201, first.text
        before = snapshot(session)

        second = decide(client, item_id, **flag(case_id=case_id))

        assert second.status_code == 200, second.text
        assert second.json() == {**first.json(), "duplicate": True}
        assert snapshot(session) == before

    def test_f3_flag_changes_no_status_thread_or_document(
        self, client: TestClient, session: Session
    ) -> None:
        case_id = company_case(session, status="awaiting_client", thread_key="<older@x>")
        item_id = post_thread_email(client, thread_key=THREAD)
        assert decide(client, item_id, **flag(case_id=case_id)).status_code == 201
        assert case(session, case_id).status == "awaiting_client"
        assert threads(session, case_id) == [("folder", "<older@x>")]
        assert documents(session, case_id) == []

    def test_f4_flag_raised_event(self, client: TestClient, session: Session) -> None:
        case_id = company_case(session)
        item_id = post_thread_email(client)
        body = decide(
            client, item_id, **flag(case_id=case_id, confidence=0.55, reason="unsure")
        ).json()
        [event] = decision_events(session)
        assert event.type == "flag_raised"
        assert str(event.case_id) == case_id
        assert event.payload["inbound_item_id"] == item_id
        assert event.payload["flag_id"] == body["flag_id"]
        assert event.payload["kind"] == "company_mismatch"
        assert event.payload["decided_by"] == "agent"
        assert event.payload["confidence"] == pytest.approx(0.55)
        assert event.payload["reason"] == "unsure"

    def test_f4_flag_raised_event_without_case(self, client: TestClient, session: Session) -> None:
        item_id = post_thread_email(client)
        decide(client, item_id, **flag())
        [event] = decision_events(session)
        assert event.type == "flag_raised"
        assert event.case_id is None


# --- the whole call ------------------------------------------------------------------------


class TestWholeCall:
    def test_one_decision_writes_exactly_one_decision_event(
        self, client: TestClient, session: Session
    ) -> None:
        case_id = company_case(session)
        items = [post_thread_email(client) for _ in range(4)]
        decide(client, items[0], **link(case_id))
        decide(client, items[1], **new_case())
        decide(client, items[2], **noise())
        decide(client, items[3], **flag())
        assert [e.type for e in decision_events(session)] == list(DECISION_EVENTS)
        for item_id in items:
            assert len(decision_events(session, item_id)) == 1

    def test_reason_is_not_written_to_the_logs(
        self, client: TestClient, session: Session, caplog: pytest.LogCaptureFixture
    ) -> None:
        secret = "REASON-TEXT-MUST-NOT-BE-LOGGED-7f3a"
        case_id = company_case(session)
        items = [post_thread_email(client) for _ in range(3)]
        with caplog.at_level(logging.DEBUG):
            assert decide(client, items[0], **link(case_id, reason=secret)).status_code == 201
            assert decide(client, items[1], **flag(reason=secret)).status_code == 201
            assert decide(client, items[2], **noise(reason=secret)).status_code == 201
            assert decide(client, items[0], **link(case_id, reason=secret)).status_code == 200
        assert secret not in caplog.text

    def test_s1_long_content_type_is_kept_in_documents(
        self, client: TestClient, session: Session
    ) -> None:
        content_type = "application/pdf; " + "x" * (255 - len("application/pdf; "))
        assert len(content_type) == 255
        case_id = company_case(session)
        item_id = post_thread_email(client, attachments=[attachment("a.pdf", SHA_A, content_type)])
        response = decide(client, item_id, **link(case_id))
        assert response.status_code == 201, response.text
        [doc] = documents(session, case_id)
        assert doc.content_type == content_type

    def test_s1_documents_content_type_column_holds_255_characters(self, session: Session) -> None:
        length = session.execute(
            text(
                "SELECT character_maximum_length FROM information_schema.columns "
                "WHERE table_name = 'documents' AND column_name = 'content_type'"
            )
        ).scalar_one()
        assert length == 255


# --- R11: concurrent decisions on one email ------------------------------------------------


@pytest.fixture
def live_client(migrated_engine: Engine) -> Iterator[TestClient]:
    """A client whose requests commit to the test database, each in its own session."""
    app = create_app()
    app.dependency_overrides[get_engine] = lambda: migrated_engine
    app.dependency_overrides[get_settings] = api_settings
    yield TestClient(app)
    app.dependency_overrides.clear()


@pytest.fixture
def live_data(migrated_engine: Engine) -> Iterator[dict[str, Any]]:
    """Committed rows for a race: one email and one open case, removed afterwards."""
    marker = f"race-{uuid.uuid4()}@x.example"
    with Session(migrated_engine) as s:
        open_case = Case(source="folder", status="in_progress", sender=marker)
        other_case = Case(source="folder", status="in_progress", sender=marker)
        record = InboundItemRecord(
            source="folder",
            external_id=f"<{marker}>",
            message_id=f"<{marker}>",
            thread_key=f"<{marker}>",
            sender=marker,
            received_at="2026-12-04T13:47:00Z",
        )
        s.add_all([open_case, other_case, record])
        s.flush()
        s.add(
            InboundAttachment(
                inbound_item_id=record.id,
                position=0,
                filename="a.pdf",
                content_type="application/pdf",
                size=1,
                sha256=SHA_A,
            )
        )
        s.commit()
        data = {
            "marker": marker,
            "item_id": str(record.id),
            "case_id": str(open_case.id),
            "other_case_id": str(other_case.id),
        }
    yield data
    with migrated_engine.begin() as conn:
        item_uuid = uuid.UUID(data["item_id"])
        conn.execute(delete(CaseFlag).where(CaseFlag.inbound_item_id == item_uuid))
        conn.execute(delete(Document).where(Document.inbound_item_id == item_uuid))
        conn.execute(
            delete(Event).where(Event.payload["inbound_item_id"].astext == data["item_id"])
        )
        conn.execute(delete(InboundItemRecord).where(InboundItemRecord.id == item_uuid))
        conn.execute(delete(Case).where(Case.sender == marker))


def _race(
    engine: Engine, client: TestClient, item_id: str, bodies: list[dict[str, Any]]
) -> list[Response]:
    """Send the decisions at once while the email's row is locked, then release it.

    The lock makes both requests wait at the same point, so they really overlap. The second
    request may queue behind the first rather than behind the holder, so any blocked backend
    of this database counts; the test fails if they do not all wait before the deadline.
    """
    responses: list[Response] = []
    lock_conn = engine.connect()
    lock_tx = lock_conn.begin()
    lock_conn.execute(
        text("SELECT id FROM inbound_items WHERE id = :id FOR UPDATE"), {"id": item_id}
    )
    holder = lock_conn.execute(text("SELECT pg_backend_pid()")).scalar_one()
    start = threading.Barrier(len(bodies))

    def send(body: dict[str, Any]) -> None:
        start.wait()
        headers, sent = keyed(body)
        responses.append(client.post(f"/inbound/{item_id}/decision", json=sent, headers=headers))

    workers = [threading.Thread(target=send, args=(body,)) for body in bodies]
    all_waited = False
    try:
        for worker in workers:
            worker.start()
        deadline = time.monotonic() + 5
        with engine.connect() as watch:
            while time.monotonic() < deadline:
                waiting = watch.execute(
                    text(
                        "SELECT count(*) FROM pg_stat_activity "
                        "WHERE datname = current_database() AND pid <> :holder "
                        "AND cardinality(pg_blocking_pids(pid)) > 0"
                    ),
                    {"holder": holder},
                ).scalar_one()
                watch.rollback()
                if waiting >= len(bodies):
                    all_waited = True
                    break
                time.sleep(0.02)
    finally:
        lock_tx.rollback()
        lock_conn.close()
        for worker in workers:
            worker.join(timeout=15)
    assert all_waited, "the requests did not both wait on the email's row lock, so no race ran"
    assert len(responses) == len(bodies)
    return responses


def _decision_state(engine: Engine, item_id: str, marker: str) -> dict[str, Any]:
    with Session(engine) as s:
        item_uuid = uuid.UUID(item_id)
        record = s.get(InboundItemRecord, item_uuid)
        assert record is not None
        return {
            "classification": record.classification,
            "case_id": str(record.case_id) if record.case_id else None,
            "events": s.execute(
                select(func.count())
                .select_from(Event)
                .where(
                    Event.type.in_(DECISION_EVENTS),
                    Event.payload["inbound_item_id"].astext == item_id,
                )
            ).scalar_one(),
            "documents": s.execute(
                select(func.count())
                .select_from(Document)
                .where(Document.inbound_item_id == item_uuid)
            ).scalar_one(),
            "cases": s.execute(
                select(func.count()).select_from(Case).where(Case.sender == marker)
            ).scalar_one(),
            "flags": s.execute(
                select(func.count())
                .select_from(CaseFlag)
                .where(CaseFlag.inbound_item_id == item_uuid)
            ).scalar_one(),
        }


class TestConcurrentDecisions:
    def test_r11_same_link_twice_at_once_applies_once(
        self, migrated_engine: Engine, live_client: TestClient, live_data: dict[str, Any]
    ) -> None:
        body = link(live_data["case_id"])
        responses = _race(migrated_engine, live_client, live_data["item_id"], [body, body])

        assert sorted(r.status_code for r in responses) == [200, 201]
        created = next(r for r in responses if r.status_code == 201).json()
        repeated = next(r for r in responses if r.status_code == 200).json()
        assert repeated == {**created, "duplicate": True}
        state = _decision_state(migrated_engine, live_data["item_id"], live_data["marker"])
        assert state == {
            "classification": "reply",
            "case_id": live_data["case_id"],
            "events": 1,
            "documents": 1,
            "cases": 2,
            "flags": 0,
        }

    def test_r11_same_new_case_twice_at_once_creates_one_case(
        self, migrated_engine: Engine, live_client: TestClient, live_data: dict[str, Any]
    ) -> None:
        body = new_case()
        responses = _race(migrated_engine, live_client, live_data["item_id"], [body, body])

        assert sorted(r.status_code for r in responses) == [200, 201]
        assert responses[0].json()["case_id"] == responses[1].json()["case_id"]
        state = _decision_state(migrated_engine, live_data["item_id"], live_data["marker"])
        assert state["events"] == 1
        assert state["cases"] == 3
        assert state["documents"] == 1
        assert state["case_id"] == responses[0].json()["case_id"]

    def test_r11_two_different_decisions_at_once_one_wins_one_is_409(
        self, migrated_engine: Engine, live_client: TestClient, live_data: dict[str, Any]
    ) -> None:
        first = link(live_data["case_id"])
        second = link(live_data["other_case_id"])
        responses = _race(migrated_engine, live_client, live_data["item_id"], [first, second])

        assert sorted(r.status_code for r in responses) == [201, 409]
        winner = next(r for r in responses if r.status_code == 201).json()
        loser = next(r for r in responses if r.status_code == 409).json()
        assert loser == {"detail": "inbound item already has another decision"}
        state = _decision_state(migrated_engine, live_data["item_id"], live_data["marker"])
        assert state["case_id"] == winner["case_id"]
        assert state["events"] == 1
        assert state["documents"] == 1

    def test_r11_link_and_flag_at_once_leave_one_decision(
        self, migrated_engine: Engine, live_client: TestClient, live_data: dict[str, Any]
    ) -> None:
        responses = _race(
            migrated_engine,
            live_client,
            live_data["item_id"],
            [link(live_data["case_id"]), flag(case_id=live_data["case_id"])],
        )

        assert sorted(r.status_code for r in responses) == [201, 409]
        winner = next(r for r in responses if r.status_code == 201).json()
        state = _decision_state(migrated_engine, live_data["item_id"], live_data["marker"])
        assert state["events"] == 1
        if winner["kind"] == "link":
            assert (state["classification"], state["flags"], state["documents"]) == ("reply", 0, 1)
        else:
            assert (state["case_id"], state["flags"], state["documents"]) == (None, 1, 0)
