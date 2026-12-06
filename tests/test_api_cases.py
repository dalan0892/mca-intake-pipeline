import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from mca_intake.api.cases import (
    CaseFacts,
    CaseFlagOut,
    CaseLink,
    Match,
    RankedCase,
    normalize_company,
    order_flags,
    rank_candidates,
)
from mca_intake.db.models import (
    Case,
    CaseFlag,
    CaseThread,
    Document,
    Event,
    InboundItemRecord,
    Outbox,
)

T0 = datetime(2026, 12, 1, tzinfo=UTC)
THREAD = "<first@mail.gmail.com>"


def add_case(
    session: Session,
    *,
    status: str = "in_progress",
    company: str | None = "Marbleton Deli Corp",
    sender: str = "mike@summitbridge.example",
    age_days: int = 0,
    thread: tuple[str, str] | None = ("folder", THREAD),
) -> uuid.UUID:
    case = Case(
        source="folder",
        status=status,
        company_name=company,
        sender=sender,
        thread_key=thread[1] if thread else None,
        updated_at=T0 - timedelta(days=age_days),
    )
    session.add(case)
    session.flush()
    if thread is not None:
        session.add(CaseThread(case_id=case.id, source=thread[0], thread_key=thread[1]))
    session.flush()
    return case.id


def add_email(session: Session, **fields: Any) -> uuid.UUID:
    values: dict[str, Any] = {
        "source": "folder",
        "external_id": f"<{uuid.uuid4()}@x>",
        "sender": "mike@summitbridge.example",
        "received_at": T0,
    }
    values.update(fields)
    values.setdefault("message_id", values["external_id"])
    item = InboundItemRecord(**values)
    session.add(item)
    session.flush()
    return item.id


def candidates(client: TestClient, item_id: uuid.UUID) -> list[dict[str, Any]]:
    response = client.get(f"/inbound/{item_id}/candidates")
    assert response.status_code == 200
    result: list[dict[str, Any]] = response.json()
    return result


@pytest.mark.db
class TestCandidates:
    def test_reply_in_the_thread_of_a_case_gives_that_case(
        self, client: TestClient, session: Session
    ) -> None:
        case_id = add_case(session)
        item_id = add_email(session, thread_key=THREAD, references=[THREAD])

        [found] = candidates(client, item_id)

        assert found["case_id"] == str(case_id)
        assert found["match"] == "thread"
        assert found["open"] is True
        assert found["company_name"] == "Marbleton Deli Corp"

    def test_reply_to_our_email_in_a_new_thread_gives_its_case(
        self, client: TestClient, session: Session
    ) -> None:
        case_id = add_case(session)
        session.add(Outbox(case_id=case_id, channel="email", message_id_header="<ob7@intake>"))
        session.flush()
        item_id = add_email(
            session, thread_key="<new@x>", in_reply_to="<ob7@intake>", references=["<ob7@intake>"]
        )

        assert [(c["case_id"], c["match"]) for c in candidates(client, item_id)] == [
            (str(case_id), "our_email")
        ]

    def test_reference_to_an_email_already_in_a_case_gives_that_case(
        self, client: TestClient, session: Session
    ) -> None:
        case_id = add_case(session, thread=None)
        add_email(session, message_id="<earlier@x>", case_id=case_id)
        item_id = add_email(session, thread_key="<other@x>", references=["<earlier@x>"])

        assert [(c["case_id"], c["match"]) for c in candidates(client, item_id)] == [
            (str(case_id), "references")
        ]

    def test_thread_of_two_cases_gives_both_newest_open_first(
        self, client: TestClient, session: Session
    ) -> None:
        old = add_case(session, age_days=5)
        new = add_case(session, company="Queens Auto Repair LLC", age_days=1)
        item_id = add_email(session, thread_key=THREAD)

        assert [c["case_id"] for c in candidates(client, item_id)] == [str(new), str(old)]

    def test_closed_case_is_a_candidate_marked_not_open_after_open_ones(
        self, client: TestClient, session: Session
    ) -> None:
        closed = add_case(session, status="complete", age_days=0)
        open_case = add_case(session, age_days=9)
        item_id = add_email(session, thread_key=THREAD)

        found = candidates(client, item_id)

        assert [(c["case_id"], c["open"]) for c in found] == [
            (str(open_case), True),
            (str(closed), False),
        ]

    def test_email_without_thread_or_references_has_no_candidates(
        self, client: TestClient, session: Session
    ) -> None:
        add_case(session)
        item_id = add_email(session, thread_key="<fresh@x>")

        assert candidates(client, item_id) == []

    def test_same_sender_alone_gives_no_candidate(
        self, client: TestClient, session: Session
    ) -> None:
        add_case(session, sender="cpa@kleinaccounting.example")
        item_id = add_email(session, sender="cpa@kleinaccounting.example", thread_key="<t38@x>")

        assert candidates(client, item_id) == []

    def test_same_thread_key_from_another_source_gives_no_candidate(
        self, client: TestClient, session: Session
    ) -> None:
        add_case(session, thread=("gmail", THREAD))
        item_id = add_email(session, source="folder", thread_key=THREAD)

        assert candidates(client, item_id) == []

    def test_case_reached_two_ways_is_listed_once_with_the_strongest_link(
        self, client: TestClient, session: Session
    ) -> None:
        case_id = add_case(session)
        session.add(Outbox(case_id=case_id, channel="email", message_id_header="<ob1@intake>"))
        session.flush()
        item_id = add_email(session, thread_key=THREAD, references=["<ob1@intake>"])

        assert [(c["case_id"], c["match"]) for c in candidates(client, item_id)] == [
            (str(case_id), "our_email")
        ]

    def test_references_to_two_cases_give_both(self, client: TestClient, session: Session) -> None:
        first = add_case(session, thread=None, age_days=2)
        second = add_case(session, thread=None, age_days=1)
        add_email(session, message_id="<a@x>", case_id=first)
        add_email(session, message_id="<b@x>", case_id=second)
        item_id = add_email(session, references=["<a@x>", "<b@x>"])

        assert [c["case_id"] for c in candidates(client, item_id)] == [str(second), str(first)]

    def test_reference_to_a_case_comes_before_a_thread_match(
        self, client: TestClient, session: Session
    ) -> None:
        by_thread = add_case(session, age_days=0)
        by_reference = add_case(session, thread=None, age_days=5)
        add_email(session, message_id="<in-case@x>", case_id=by_reference)
        item_id = add_email(session, thread_key=THREAD, references=["<in-case@x>"])

        assert [(c["case_id"], c["match"]) for c in candidates(client, item_id)] == [
            (str(by_reference), "references"),
            (str(by_thread), "thread"),
        ]

    def test_looking_up_candidates_writes_nothing(
        self, client: TestClient, session: Session
    ) -> None:
        case_id = add_case(session)
        session.add(Outbox(case_id=case_id, channel="email", message_id_header="<ob9@intake>"))
        session.flush()
        item_id = add_email(session, thread_key=THREAD, references=["<ob9@intake>"])
        tables = (Event, Case, CaseThread, InboundItemRecord, Outbox)
        before = [session.scalar(select(func.count()).select_from(t)) for t in tables]

        assert candidates(client, item_id)
        session.expire_all()

        assert [session.scalar(select(func.count()).select_from(t)) for t in tables] == before
        item = session.get(InboundItemRecord, item_id)
        assert item is not None
        assert item.case_id is None
        assert item.classification is None

    def test_email_does_not_find_a_case_through_itself(
        self, client: TestClient, session: Session
    ) -> None:
        case_id = add_case(session, thread=None)
        item_id = add_email(
            session, message_id="<self@x>", references=["<self@x>"], case_id=case_id
        )

        assert candidates(client, item_id) == []

    def test_unknown_email_is_404(self, client: TestClient) -> None:
        assert client.get(f"/inbound/{uuid.uuid4()}/candidates").status_code == 404

    def test_email_id_must_be_a_uuid(self, client: TestClient) -> None:
        assert client.get("/inbound/nope/candidates").status_code == 422


@pytest.mark.db
class TestCasesByCompany:
    def test_company_matches_ignoring_case_and_extra_spaces(
        self, client: TestClient, session: Session
    ) -> None:
        case_id = add_case(session, company="  Sunrise   Deli Inc ")
        add_case(session, company="Sunrise Bakery Inc")

        response = client.get("/cases", params={"company": "sunrise deli INC"})

        assert response.status_code == 200
        assert [c["case_id"] for c in response.json()] == [str(case_id)]

    def test_tabs_and_newlines_in_a_stored_name_do_not_matter(
        self, client: TestClient, session: Session
    ) -> None:
        case_id = add_case(session, company="\tSunrise\nDeli Inc\n")

        found = client.get("/cases", params={"company": "Sunrise Deli Inc"}).json()

        assert [c["case_id"] for c in found] == [str(case_id)]

    def test_unknown_company_gives_no_cases(self, client: TestClient, session: Session) -> None:
        add_case(session)

        assert client.get("/cases", params={"company": "Nobody LLC"}).json() == []

    def test_blank_company_gives_no_cases(self, client: TestClient, session: Session) -> None:
        add_case(session, company=" ")

        assert client.get("/cases", params={"company": "   "}).json() == []

    def test_company_is_required(self, client: TestClient) -> None:
        assert client.get("/cases").status_code == 422


def test_ranking_keeps_the_strongest_link_and_orders_open_then_newer() -> None:
    a, b, c = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    facts = {
        a: CaseFacts(a, open=True, updated_at=T0),
        b: CaseFacts(b, open=False, updated_at=T0 + timedelta(days=1)),
        c: CaseFacts(c, open=True, updated_at=T0 + timedelta(days=2)),
    }
    links = [
        CaseLink(a, Match.THREAD),
        CaseLink(b, Match.THREAD),
        CaseLink(c, Match.THREAD),
        CaseLink(a, Match.OUR_EMAIL),
    ]

    assert rank_candidates(links, facts) == [
        RankedCase(a, Match.OUR_EMAIL),
        RankedCase(c, Match.THREAD),
        RankedCase(b, Match.THREAD),
    ]


def test_company_names_compare_without_case_or_extra_whitespace() -> None:
    assert normalize_company("  Joe's   PIZZA\tCorp ") == "joe's pizza corp"


@pytest.mark.db
class TestCaseDetail:
    def test_case_detail_lists_threads_emails_documents_and_open_flags(
        self, client: TestClient, session: Session
    ) -> None:
        case_id = add_case(session, status="complete")
        later = add_email(session, case_id=case_id, received_at=T0 + timedelta(hours=1))
        first = add_email(session, case_id=case_id, subject="App", classification="new_application")
        add_email(session)
        session.add(
            Document(
                case_id=case_id,
                inbound_item_id=first,
                filename="a.pdf",
                content_type="application/pdf",
                sha256="a" * 64,
                storage_uri="drive://x",
                extracted={"k": "v"},
            )
        )
        session.add_all(
            [
                CaseFlag(case_id=case_id, kind="soft_one", severity="soft", created_by="human"),
                CaseFlag(case_id=case_id, kind="hard_one", severity="hard", created_by="agent"),
                CaseFlag(
                    case_id=case_id,
                    kind="done",
                    severity="hard",
                    created_by="human",
                    resolved_at=T0,
                    resolved_by="d@example.com",
                ),
                CaseFlag(
                    inbound_item_id=later, kind="email_only", severity="hard", created_by="agent"
                ),
            ]
        )
        session.flush()

        response = client.get(f"/cases/{case_id}")

        assert response.status_code == 200
        body = response.json()
        assert (body["case_id"], body["status"], body["open"]) == (str(case_id), "complete", False)
        assert body["threads"] == [{"source": "folder", "thread_key": THREAD}]
        assert [e["id"] for e in body["emails"]] == [str(first), str(later)]
        assert body["emails"][0]["subject"] == "App"
        assert "body" not in body["emails"][0]
        [document] = body["documents"]
        assert document["filename"] == "a.pdf"
        assert "extracted" not in document
        assert "storage_uri" not in document
        assert [f["kind"] for f in body["flags"]] == ["hard_one", "soft_one"]

    def test_threads_and_documents_come_oldest_first(
        self, client: TestClient, session: Session
    ) -> None:
        case_id = add_case(session, thread=None)
        session.add_all(
            [
                CaseThread(
                    case_id=case_id,
                    source="folder",
                    thread_key="<new@x>",
                    created_at=T0 + timedelta(hours=1),
                ),
                CaseThread(case_id=case_id, source="folder", thread_key="<old@x>", created_at=T0),
                Document(
                    case_id=case_id,
                    filename="new.pdf",
                    content_type="application/pdf",
                    sha256="b" * 64,
                    created_at=T0 + timedelta(hours=1),
                ),
                Document(
                    case_id=case_id,
                    filename="old.pdf",
                    content_type="application/pdf",
                    sha256="c" * 64,
                    created_at=T0,
                ),
            ]
        )
        session.flush()

        body = client.get(f"/cases/{case_id}").json()

        assert [t["thread_key"] for t in body["threads"]] == ["<old@x>", "<new@x>"]
        assert [d["filename"] for d in body["documents"]] == ["old.pdf", "new.pdf"]

    def test_reading_a_case_writes_nothing(self, client: TestClient, session: Session) -> None:
        case_id = add_case(session)
        before = session.execute(select(func.count()).select_from(Event)).scalar_one()

        assert client.get(f"/cases/{case_id}").status_code == 200

        assert session.execute(select(func.count()).select_from(Event)).scalar_one() == before
        case = session.get(Case, case_id)
        assert case is not None
        assert case.updated_at == T0

    def test_unknown_case_is_404(self, client: TestClient) -> None:
        response = client.get(f"/cases/{uuid.uuid4()}")
        assert (response.status_code, response.json()) == (404, {"detail": "case not found"})

    def test_case_id_must_be_a_uuid(self, client: TestClient) -> None:
        assert client.get("/cases/not-a-uuid").status_code == 422


def test_hard_flags_come_first_then_oldest() -> None:
    def flag(severity: str, hours: int) -> CaseFlagOut:
        return CaseFlagOut(
            id=uuid.uuid4(),
            inbound_item_id=None,
            kind=f"{severity}{hours}",
            severity=severity,
            reason="",
            created_by="human",
            created_at=T0 + timedelta(hours=hours),
        )

    flags = [flag("soft", 0), flag("hard", 2), flag("hard", 1)]

    assert [f.kind for f in order_flags(flags)] == ["hard1", "hard2", "soft0"]
