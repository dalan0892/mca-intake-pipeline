"""Acceptance tests: the service layer, rules apart from HTTP (`mca_intake.services`).

Each test names the rule of the step's contract it checks (1-9) in its name. Services are
called directly on the test's session; the HTTP API is called through the test client on the
same session, so both see the same data.
"""

import ast
import importlib
import tomllib
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Annotated, Any

import pytest
from fastapi import Depends, HTTPException
from fastapi.testclient import TestClient
from httpx import Response
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

import factories
from factories import (
    api_settings,
    attachment,
    bearer,
    email,
    new_message_id,
    seed_case,
    seed_email,
)
from mca_intake.api.app import create_app
from mca_intake.api.deps import get_session
from mca_intake.config import get_settings
from mca_intake.db.models import (
    Case,
    CaseFlag,
    CaseThread,
    Document,
    Event,
    InboundAttachment,
    InboundItemRecord,
    Outbox,
)
from mca_intake.domain import (
    CaseCreatedPayload,
    DecisionKind,
    DecisionPayload,
    EventType,
    InboundReceivedPayload,
    Role,
)
from mca_intake.errors import (
    ConflictError,
    ExternalIdConflictError,
    IntakeError,
    NotFoundError,
    ValidationFailed,
)

# The service modules are imported by name, so only this file fails while they do not exist.
case_services = importlib.import_module("mca_intake.services.cases")
decision_services = importlib.import_module("mca_intake.services.decisions")
event_services = importlib.import_module("mca_intake.services.events")
inbound_services = importlib.import_module("mca_intake.services.inbound")

ROOT = Path(__file__).resolve().parents[2]
PACKAGE = ROOT / "src" / "mca_intake"
SERVICES = PACKAGE / "services"
ROUTERS = ("inbound", "cases", "decisions")
COMPANY = "Marbleton Deli Corp"
SHA_A = "a" * 64
SHA_B = "b" * 64
ITEM_NOT_FOUND = "inbound item not found"
CASE_NOT_FOUND = "case not found"
ANOTHER_DECISION = "inbound item already has another decision"
CASE_CLOSED = "case is closed"
EXTERNAL_ID_TAKEN = "external_id is already used by an email with another Message-ID"
TABLES = (
    Case,
    InboundItemRecord,
    InboundAttachment,
    CaseThread,
    CaseFlag,
    Document,
    Event,
    Outbox,
)

db = pytest.mark.db


# --- helpers -------------------------------------------------------------------------------


def state_counts(session: Session) -> dict[str, int]:
    """Rows per table and events per type: the database state a call can change."""
    session.flush()
    result = {
        model.__tablename__: session.execute(select(func.count()).select_from(model)).scalar_one()
        for model in TABLES
    }
    for event_type, number in session.execute(
        select(Event.type, func.count()).group_by(Event.type)
    ).all():
        result[f"event:{event_type}"] = number
    return result


def delta(before: dict[str, int], after: dict[str, int]) -> dict[str, int]:
    """What changed between two `counts`, without the keys that stayed the same."""
    keys = before.keys() | after.keys()
    changes = {key: after.get(key, 0) - before.get(key, 0) for key in keys}
    return {key: change for key, change in changes.items() if change}


def labelled(value: Any, labels: dict[str, str]) -> Any:
    """`value` with known ids replaced by their labels and any other UUID by "<uuid>"."""
    if isinstance(value, dict):
        return {key: labelled(item, labels) for key, item in value.items()}
    if isinstance(value, list):
        return [labelled(item, labels) for item in value]
    if isinstance(value, uuid.UUID):
        value = str(value)
    if isinstance(value, str):
        if value in labels:
            return labels[value]
        try:
            uuid.UUID(value)
        except ValueError:
            return value
        return "<uuid>"
    return value


def dumped(model: BaseModel) -> Any:
    return model.model_dump(mode="json")


def events_of_item(session: Session, item_id: str) -> list[Event]:
    session.flush()
    session.expire_all()
    return list(
        session.scalars(
            select(Event)
            .where(Event.payload["inbound_item_id"].astext == item_id)
            .order_by(Event.id)
        )
    )


def flags_of_item(session: Session, item_id: str) -> list[CaseFlag]:
    session.flush()
    session.expire_all()
    return list(
        session.scalars(select(CaseFlag).where(CaseFlag.inbound_item_id == uuid.UUID(item_id)))
    )


def stored_item(session: Session, item_id: str) -> InboundItemRecord:
    session.flush()
    session.expire_all()
    record = session.get(InboundItemRecord, uuid.UUID(item_id))
    assert record is not None
    return record


def submission(**fields: Any) -> dict[str, Any]:
    """The body of `POST /inbound`: an email in a fresh thread with two PDFs."""
    body: dict[str, Any] = {
        "thread_key": new_message_id(),
        "subject": f"{COMPANY} / New Submission",
        "body": "Please see attached.",
        "attachments": [attachment("App.pdf", SHA_A), attachment("Oct.pdf", SHA_B)],
    }
    body.update(fields)
    return email(**body)


def post_submission(client: TestClient, **fields: Any) -> str:
    return factories.post_inbound(client, submission(**fields))


AS_ROLE = "as_role"
"""The key in a body built here that names its author: the role whose API key sends it.

It is taken out before the body goes to the API or to a service; the author is the key's role
(or the service's `actor`), never a field of the body.
"""


def split_author(body: dict[str, Any]) -> tuple[Role, dict[str, Any]]:
    """The author a body built here names, and the body without it."""
    sent = dict(body)
    return Role(sent.pop(AS_ROLE, Role.HUMAN)), sent


def post_keyed(client: TestClient, path: str, body: dict[str, Any]) -> Response:
    """POST a body built here with the API key of its author."""
    role, sent = split_author(body)
    response: Response = client.post(path, json=sent, headers=bearer(role))
    return response


def decision_body(kind: str, case_id: str) -> dict[str, Any]:
    """A valid decision of each kind; `case_id` is an open case of the same company."""
    bodies: dict[str, dict[str, Any]] = {
        "link": {"kind": "link", AS_ROLE: "human", "case_id": case_id, "reason": "same"},
        "new_case": {
            "kind": "new_case",
            AS_ROLE: "agent",
            "confidence": 0.93,
            "company": COMPANY,
            "previous_case_id": case_id,
            "reason": "new deal",
        },
        "noise": {"kind": "noise", AS_ROLE: "filter", "reason": "auto-reply"},
        "flag": {
            "kind": "flag",
            AS_ROLE: "agent",
            "flag_kind": "company_mismatch",
            "classification": "reply",
            "case_id": case_id,
            "reason": "other company",
        },
    }
    return bodies[kind]


def service_decide(
    session: Session, item_id: str, body: dict[str, Any], actor: Role | None = None
) -> Any:
    author, sent = split_author(body)
    decision = decision_services.DecisionIn.model_validate(sent)
    out = decision_services.record_decision(
        session, uuid.UUID(item_id), decision, actor=actor or author
    )
    session.flush()
    return dumped(out)


def http_decide(client: TestClient, item_id: str, body: dict[str, Any]) -> Any:
    response = post_keyed(client, f"/inbound/{item_id}/decision", body)
    assert response.status_code == 201, response.text
    return response.json()


def flag_in(**fields: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "kind": "missing_statement",
        "severity": "soft",
        AS_ROLE: "human",
        "reason": "November statement missing",
    }
    body.update(fields)
    return body


def service_flag(session: Session, body: dict[str, Any], actor: Role) -> Any:
    _, sent = split_author(body)
    out = decision_services.create_flag(
        session, decision_services.FlagIn.model_validate(sent), actor=actor
    )
    session.flush()
    return dumped(out)


def imported_modules(source: Path) -> set[str]:
    """Every module a Python file imports, at any depth of its tree."""
    names: set[str] = set()
    for node in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            names.add(node.module)
            names.update(f"{node.module}.{alias.name}" for alias in node.names)
    return names


def imports_package(modules: set[str], package: str) -> bool:
    return any(name == package or name.startswith(f"{package}.") for name in modules)


def service_files() -> list[Path]:
    return sorted(SERVICES.rglob("*.py"))


def forbidden_contracts() -> list[dict[str, Any]]:
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    contracts: list[dict[str, Any]] = pyproject["tool"]["importlinter"]["contracts"]
    return [contract for contract in contracts if contract.get("type") == "forbidden"]


def forbidden_pairs() -> set[tuple[str, str]]:
    """(source, forbidden) for every forbidden-modules contract in pyproject.toml."""
    return {
        (source, forbidden)
        for contract in forbidden_contracts()
        for source in contract["source_modules"]
        for forbidden in contract["forbidden_modules"]
    }


# --- rule 1: services give what the API gives ----------------------------------------------


@db
class TestRule1ServicesMatchTheApi:
    def test_rule1_store_inbound_stores_what_post_inbound_stores(
        self, session: Session, client: TestClient
    ) -> None:
        by_service = submission()
        by_http = submission()

        before = state_counts(session)
        stored = inbound_services.store_inbound(
            session, inbound_services.InboundIn.model_validate(by_service)
        )
        session.flush()
        service_delta = delta(before, state_counts(session))

        before = state_counts(session)
        response = client.post("/inbound", json=by_http)
        assert response.status_code == 201, response.text
        http_delta = delta(before, state_counts(session))

        assert stored.duplicate is False
        assert (
            service_delta
            == http_delta
            == {
                "inbound_items": 1,
                "inbound_attachments": 2,
                "events": 1,
                "event:inbound_received": 1,
            }
        )
        service_id, http_id = str(stored.id), response.json()["id"]
        varying = {"id", "message_id", "external_id", "thread_key", "created_at"}
        service_view = client.get(f"/inbound/{service_id}").json()
        http_view = client.get(f"/inbound/{http_id}").json()
        assert service_view["message_id"] == by_service["message_id"]
        assert {k: v for k, v in service_view.items() if k not in varying} == {
            k: v for k, v in http_view.items() if k not in varying
        }
        service_events = events_of_item(session, service_id)
        http_events = events_of_item(session, http_id)
        assert [(e.type, e.case_id, e.payload) for e in service_events] == [
            ("inbound_received", None, {"inbound_item_id": service_id, "source": "folder"})
        ]
        assert [(e.type, e.case_id) for e in http_events] == [("inbound_received", None)]

    def test_rule1_store_inbound_repeat_is_a_duplicate_like_the_api(
        self, session: Session, client: TestClient
    ) -> None:
        body = submission()
        first = inbound_services.store_inbound(
            session, inbound_services.InboundIn.model_validate(body)
        )
        session.flush()

        before = state_counts(session)
        again = inbound_services.store_inbound(
            session, inbound_services.InboundIn.model_validate(body)
        )
        session.flush()
        assert (again.id, again.duplicate) == (first.id, True)
        assert delta(before, state_counts(session)) == {}

        response = client.post("/inbound", json=body)
        assert response.status_code == 200, response.text
        assert response.json() == {"id": str(first.id), "duplicate": True}
        assert delta(before, state_counts(session)) == {}

    def test_rule1_get_inbound_equals_get_inbound_by_id(
        self, session: Session, client: TestClient
    ) -> None:
        item_id = post_submission(
            client,
            in_reply_to=new_message_id(),
            references=[new_message_id(), new_message_id()],
            headers=[["Subject", "New Submission"], ["X-Mailer", "test"]],
        )
        out = inbound_services.get_inbound(session, uuid.UUID(item_id))
        response = client.get(f"/inbound/{item_id}")
        assert response.status_code == 200
        assert dumped(out) == response.json()
        assert [a["filename"] for a in dumped(out)["attachments"]] == ["App.pdf", "Oct.pdf"]

    def test_rule1_list_new_equals_get_inbound_new(
        self, session: Session, client: TestClient
    ) -> None:
        ids = [
            post_submission(client, received_at=f"2026-12-0{day}T10:00:00Z") for day in (3, 1, 2)
        ]
        decided = post_submission(client)
        http_decide(client, decided, decision_body("noise", ""))

        for limit in (2, 50):
            service_list = [dumped(s) for s in inbound_services.list_new(session, limit)]
            response = client.get("/inbound/new", params={"limit": limit})
            assert response.status_code == 200
            assert service_list == response.json()
        listed = [s.id for s in inbound_services.list_new(session, 50)]
        assert uuid.UUID(decided) not in listed
        assert [str(i) for i in listed if str(i) in ids] == [ids[1], ids[2], ids[0]]

    @pytest.mark.parametrize("kind", ["link", "new_case", "noise", "flag"])
    def test_rule1_record_decision_changes_what_the_api_changes(
        self, session: Session, client: TestClient, kind: str
    ) -> None:
        def run(decide: Callable[[str, dict[str, Any]], Any]) -> tuple[Any, ...]:
            case_id = str(seed_case(session, company_name=COMPANY))
            item_id = post_submission(client)
            labels = {item_id: "ITEM", case_id: "CASE"}
            before = state_counts(session)
            out = decide(item_id, decision_body(kind, case_id))
            changes = delta(before, state_counts(session))
            item = stored_item(session, item_id)
            events = [
                (e.type, labelled(e.case_id, labels), labelled(e.payload, labels))
                for e in events_of_item(session, item_id)
                if e.type != "inbound_received"
            ]
            flags = [
                (labelled(f.case_id, labels), f.kind, f.severity, f.created_by, f.reason)
                for f in flags_of_item(session, item_id)
            ]
            state = (
                item.decision,
                item.classification,
                labelled(item.case_id, labels),
                labelled(item.decision_case_id, labels),
            )
            return labelled(out, labels), changes, events, flags, state

        by_service = run(lambda item_id, body: service_decide(session, item_id, body))
        by_http = run(lambda item_id, body: http_decide(client, item_id, body))

        assert by_service == by_http
        out, changes, events, _, _ = by_service
        assert out["kind"] == kind
        assert out["duplicate"] is False
        assert changes
        assert len(events) == 1

    def test_rule1_decision_by_service_repeats_through_the_api(
        self, session: Session, client: TestClient
    ) -> None:
        case_id = str(seed_case(session, company_name=COMPANY))
        item_id = post_submission(client)
        body = decision_body("link", case_id)
        first = service_decide(session, item_id, body)

        before = state_counts(session)
        response = post_keyed(client, f"/inbound/{item_id}/decision", body)
        assert response.status_code == 200, response.text
        assert response.json() == {**first, "duplicate": True}
        assert delta(before, state_counts(session)) == {}

    def test_rule1_create_flag_changes_what_post_flags_changes(
        self, session: Session, client: TestClient
    ) -> None:
        def run(create: Callable[[dict[str, Any]], Any]) -> tuple[Any, ...]:
            case_id = str(seed_case(session))
            item_id = str(seed_email(session))
            labels = {item_id: "ITEM", case_id: "CASE"}
            body = flag_in(case_id=case_id, inbound_item_id=item_id, as_role="agent")
            before = state_counts(session)
            out = create(body)
            changes = delta(before, state_counts(session))
            again_before = state_counts(session)
            again = create(body)
            repeat_changes = delta(again_before, state_counts(session))
            events = [
                (e.type, labelled(e.case_id, labels), labelled(e.payload, labels))
                for e in events_of_item(session, item_id)
            ]
            assert again["id"] == out["id"]
            varying = {"id", "created_at"}
            return (
                labelled({k: v for k, v in out.items() if k not in varying}, labels),
                labelled({k: v for k, v in again.items() if k not in varying}, labels),
                changes,
                repeat_changes,
                events,
            )

        def by_http(body: dict[str, Any]) -> Any:
            response = post_keyed(client, "/flags", body)
            assert response.status_code in (200, 201), response.text
            return response.json()

        by_service = run(lambda body: service_flag(session, body, split_author(body)[0]))
        assert by_service == run(by_http)
        out, again, changes, repeat_changes, _ = by_service
        assert (out["duplicate"], again["duplicate"]) == (False, True)
        assert changes == {"case_flags": 1, "events": 1, "event:flag_raised": 1}
        assert repeat_changes == {}

    def test_rule1_find_candidates_equals_get_candidates(
        self, session: Session, client: TestClient
    ) -> None:
        thread = new_message_id()
        open_case = seed_case(session, company_name=COMPANY, thread_key=thread)
        closed_case = seed_case(session, status="closed", company_name=COMPANY, thread_key=thread)
        other = seed_case(session, company_name="Other LLC")
        item_id = post_submission(client, thread_key=thread)

        out = case_services.find_candidates(session, uuid.UUID(item_id))
        response = client.get(f"/inbound/{item_id}/candidates")
        assert response.status_code == 200
        assert [dumped(c) for c in out] == response.json()
        assert {c.case_id for c in out} == {open_case, closed_case}
        assert other not in {c.case_id for c in out}

    def test_rule1_find_cases_by_company_equals_get_cases(
        self, session: Session, client: TestClient
    ) -> None:
        name = f"Summit Bridge {uuid.uuid4().hex[:8]}"
        first = seed_case(session, company_name=name)
        second = seed_case(session, company_name=f"  {name.upper()} ")
        seed_case(session, company_name=f"{name} Two")

        out = case_services.find_cases_by_company(session, name.lower())
        response = client.get("/cases", params={"company": name.lower()})
        assert response.status_code == 200
        assert [dumped(c) for c in out] == response.json()
        assert {c.case_id for c in out} == {first, second}
        assert case_services.find_cases_by_company(session, "No Such Company Inc") == []

    def test_rule1_get_case_detail_equals_get_case(
        self, session: Session, client: TestClient
    ) -> None:
        case_id = str(seed_case(session, company_name=COMPANY, thread_key=new_message_id()))
        item_id = post_submission(client)
        http_decide(client, item_id, decision_body("link", case_id))
        post_keyed(client, "/flags", flag_in(case_id=case_id, severity="hard"))
        post_keyed(client, "/flags", flag_in(case_id=case_id, kind="other"))

        out = case_services.get_case_detail(session, uuid.UUID(case_id))
        response = client.get(f"/cases/{case_id}")
        assert response.status_code == 200
        assert dumped(out) == response.json()
        detail = dumped(out)
        assert len(detail["threads"]) == 2
        assert [e["id"] for e in detail["emails"]] == [item_id]
        assert len(detail["documents"]) == 2
        assert [f["severity"] for f in detail["flags"]] == ["hard", "soft"]


# --- rule 2: the author of a decision is `actor` --------------------------------------------


@db
class TestRule2ActorDecides:
    @pytest.mark.parametrize("confidence", [None, 0.79])
    @pytest.mark.parametrize("kind", ["link", "new_case"])
    def test_rule2_agent_actor_below_threshold_fails_although_body_says_human(
        self, session: Session, client: TestClient, kind: str, confidence: float | None
    ) -> None:
        case_id = str(seed_case(session, company_name=COMPANY))
        item_id = post_submission(client)
        body = {**decision_body(kind, case_id), AS_ROLE: "human", "confidence": confidence}
        before = state_counts(session)

        with pytest.raises(ValidationFailed) as caught:
            service_decide(session, item_id, body, actor=Role.AGENT)

        assert str(caught.value) == f"an agent's {kind} needs confidence >= 0.8"
        assert delta(before, state_counts(session)) == {}
        item = stored_item(session, item_id)
        assert (item.decision, item.classification, item.case_id) == (None, None, None)

    def test_rule2_validation_failed_is_a_project_error(self) -> None:
        assert issubclass(ValidationFailed, IntakeError)

    @pytest.mark.parametrize("kind", ["link", "new_case"])
    def test_rule2_agent_actor_at_threshold_passes_and_is_the_author(
        self, session: Session, client: TestClient, kind: str
    ) -> None:
        case_id = str(seed_case(session, company_name=COMPANY))
        item_id = post_submission(client)
        body = {**decision_body(kind, case_id), AS_ROLE: "human", "confidence": 0.8}

        out = service_decide(session, item_id, body, actor=Role.AGENT)

        assert out["kind"] == kind
        [event] = [e for e in events_of_item(session, item_id) if e.type != "inbound_received"]
        assert event.payload["decided_by"] == "agent"

    @pytest.mark.parametrize("confidence", [None, 0.1])
    @pytest.mark.parametrize("kind", ["link", "new_case"])
    def test_rule2_human_actor_needs_no_confidence(
        self, session: Session, client: TestClient, kind: str, confidence: float | None
    ) -> None:
        case_id = str(seed_case(session, company_name=COMPANY))
        item_id = post_submission(client)
        body = {**decision_body(kind, case_id), AS_ROLE: "human", "confidence": confidence}

        out = service_decide(session, item_id, body, actor=Role.HUMAN)

        assert (out["kind"], out["duplicate"]) == (kind, False)
        assert stored_item(session, item_id).decision == kind
        [event] = [e for e in events_of_item(session, item_id) if e.type != "inbound_received"]
        assert event.payload["decided_by"] == "human"

    @pytest.mark.parametrize(
        ("kind", "body_author", "actor", "event_type"),
        [
            ("noise", "human", Role.FILTER, "noise_received"),
            ("noise", "filter", Role.AGENT, "flag_raised"),
            ("link", "human", Role.AGENT, "case_linked"),
            ("new_case", "agent", Role.HUMAN, "case_created"),
            ("flag", "human", Role.AGENT, "flag_raised"),
            ("flag", "agent", Role.FILTER, "flag_raised"),
        ],
    )
    def test_rule2_event_author_is_actor_not_body(
        self,
        session: Session,
        client: TestClient,
        kind: str,
        body_author: str,
        actor: Role,
        event_type: str,
    ) -> None:
        case_id = str(seed_case(session, company_name=COMPANY))
        item_id = post_submission(client)
        body = {**decision_body(kind, case_id), AS_ROLE: body_author, "confidence": 0.95}

        service_decide(session, item_id, body, actor=actor)

        [event] = [e for e in events_of_item(session, item_id) if e.type != "inbound_received"]
        assert event.type == event_type
        assert event.payload["decided_by"] == actor.value

    def test_rule2_flag_decision_flag_author_is_actor(
        self, session: Session, client: TestClient
    ) -> None:
        case_id = str(seed_case(session, company_name=COMPANY))
        item_id = post_submission(client)
        body = {**decision_body("flag", case_id), AS_ROLE: "human"}

        out = service_decide(session, item_id, body, actor=Role.AGENT)

        [flag] = flags_of_item(session, item_id)
        assert str(flag.id) == out["flag_id"]
        assert (flag.created_by, flag.severity) == ("agent", "hard")


# --- rule 3: the author of a flag is `actor` ------------------------------------------------


@db
class TestRule3FlagActor:
    @pytest.mark.parametrize(
        ("body_author", "actor"),
        [("human", Role.AGENT), ("agent", Role.FILTER), ("filter", Role.HUMAN)],
    )
    def test_rule3_flag_and_event_author_is_actor(
        self, session: Session, body_author: str, actor: Role
    ) -> None:
        case_id = seed_case(session)
        item_id = seed_email(session)
        body = flag_in(case_id=str(case_id), inbound_item_id=str(item_id), as_role=body_author)

        out = service_flag(session, body, actor)

        assert out["created_by"] == actor.value
        assert out["duplicate"] is False
        [flag] = flags_of_item(session, str(item_id))
        assert flag.created_by == actor.value
        [event] = [e for e in events_of_item(session, str(item_id)) if e.type == "flag_raised"]
        assert event.payload["created_by"] == actor.value
        assert event.payload["flag_id"] == out["id"]
        assert event.case_id == case_id

    def test_rule3_flag_on_case_only_takes_actor(self, session: Session) -> None:
        case_id = seed_case(session)
        out = service_flag(session, flag_in(case_id=str(case_id)), Role.FILTER)
        session.expire_all()
        flag = session.get(CaseFlag, uuid.UUID(out["id"]))
        assert flag is not None
        assert (flag.created_by, flag.case_id, flag.inbound_item_id) == ("filter", case_id, None)


# --- rule 4: project exceptions, no fastapi -------------------------------------------------


def _assert_project_error(caught: pytest.ExceptionInfo[Exception], text: str) -> None:
    assert isinstance(caught.value, IntakeError)
    assert not isinstance(caught.value, HTTPException)
    assert str(caught.value) == text


@db
class TestRule4ProjectExceptions:
    def test_rule4_get_inbound_unknown_raises_not_found(self, session: Session) -> None:
        with pytest.raises(NotFoundError) as caught:
            inbound_services.get_inbound(session, uuid.uuid4())
        _assert_project_error(caught, ITEM_NOT_FOUND)

    def test_rule4_find_candidates_unknown_raises_not_found(self, session: Session) -> None:
        with pytest.raises(NotFoundError) as caught:
            case_services.find_candidates(session, uuid.uuid4())
        _assert_project_error(caught, ITEM_NOT_FOUND)

    def test_rule4_get_case_detail_unknown_raises_not_found(self, session: Session) -> None:
        with pytest.raises(NotFoundError) as caught:
            case_services.get_case_detail(session, uuid.uuid4())
        _assert_project_error(caught, CASE_NOT_FOUND)

    def test_rule4_store_inbound_taken_external_id_raises_conflict(
        self, session: Session, client: TestClient
    ) -> None:
        first = submission()
        factories.post_inbound(client, first)
        clash = {**submission(), "external_id": first["external_id"]}
        with pytest.raises(ExternalIdConflictError) as caught:
            inbound_services.store_inbound(
                session, inbound_services.InboundIn.model_validate(clash)
            )
        _assert_project_error(caught, EXTERNAL_ID_TAKEN)

    def test_rule4_decision_on_unknown_item_raises_not_found(self, session: Session) -> None:
        case_id = str(seed_case(session))
        with pytest.raises(NotFoundError) as caught:
            service_decide(session, str(uuid.uuid4()), decision_body("link", case_id))
        _assert_project_error(caught, ITEM_NOT_FOUND)

    @pytest.mark.parametrize("kind", ["link", "new_case"])
    def test_rule4_decision_naming_unknown_case_raises_not_found(
        self, session: Session, client: TestClient, kind: str
    ) -> None:
        item_id = post_submission(client)
        with pytest.raises(NotFoundError) as caught:
            service_decide(session, item_id, decision_body(kind, str(uuid.uuid4())))
        _assert_project_error(caught, CASE_NOT_FOUND)

    def test_rule4_link_to_closed_case_raises_conflict(
        self, session: Session, client: TestClient
    ) -> None:
        case_id = str(seed_case(session, status="closed"))
        item_id = post_submission(client)
        with pytest.raises(ConflictError) as caught:
            service_decide(session, item_id, decision_body("link", case_id))
        _assert_project_error(caught, CASE_CLOSED)

    def test_rule4_another_decision_raises_conflict(
        self, session: Session, client: TestClient
    ) -> None:
        case_id = str(seed_case(session))
        item_id = post_submission(client)
        http_decide(client, item_id, decision_body("noise", case_id))
        with pytest.raises(ConflictError) as caught:
            service_decide(session, item_id, decision_body("link", case_id))
        _assert_project_error(caught, ANOTHER_DECISION)

    @pytest.mark.parametrize(
        ("field", "text"), [("case_id", CASE_NOT_FOUND), ("inbound_item_id", ITEM_NOT_FOUND)]
    )
    def test_rule4_flag_on_unknown_record_raises_not_found(
        self, session: Session, field: str, text: str
    ) -> None:
        with pytest.raises(NotFoundError) as caught:
            service_flag(session, flag_in(**{field: str(uuid.uuid4())}), Role.HUMAN)
        _assert_project_error(caught, text)


def test_rule4_services_package_has_the_contract_modules() -> None:
    for name in ("inbound", "cases", "decisions", "events"):
        assert (SERVICES / f"{name}.py").is_file(), name


def test_rule4_no_service_module_imports_fastapi() -> None:
    files = service_files()
    assert files
    for path in files:
        assert not imports_package(imported_modules(path), "fastapi"), path
        assert not imports_package(imported_modules(path), "starlette"), path


# --- rule 5: services do not commit ---------------------------------------------------------


@db
class TestRule5NoCommit:
    def test_rule5_store_inbound_is_undone_by_rollback(self, session: Session) -> None:
        before = state_counts(session)
        inbound_services.store_inbound(
            session, inbound_services.InboundIn.model_validate(submission())
        )
        assert delta(before, state_counts(session))
        session.rollback()
        assert state_counts(session) == before

    @pytest.mark.parametrize("kind", ["link", "new_case", "noise", "flag"])
    def test_rule5_record_decision_is_undone_by_rollback(
        self, session: Session, client: TestClient, kind: str
    ) -> None:
        case_id = str(seed_case(session, company_name=COMPANY))
        item_id = post_submission(client)
        before = state_counts(session)

        service_decide(session, item_id, decision_body(kind, case_id))
        assert delta(before, state_counts(session))
        session.rollback()

        assert state_counts(session) == before
        assert stored_item(session, item_id).decision is None

    def test_rule5_create_flag_is_undone_by_rollback(self, session: Session) -> None:
        case_id = seed_case(session)
        before = state_counts(session)
        service_flag(session, flag_in(case_id=str(case_id)), Role.HUMAN)
        assert delta(before, state_counts(session))
        session.rollback()
        assert state_counts(session) == before

    def test_rule5_record_event_is_undone_by_rollback(self, session: Session) -> None:
        before = state_counts(session)
        event_services.record_event(
            session, None, InboundReceivedPayload(inbound_item_id=uuid.uuid4(), source="folder")
        )
        assert delta(before, state_counts(session)) == {"events": 1, "event:inbound_received": 1}
        session.rollback()
        assert state_counts(session) == before


# --- rule 6: the names tests import from the API stay importable -----------------------------


@pytest.mark.parametrize(
    ("api_module", "service_module", "names"),
    [
        ("inbound", inbound_services, ["InboundIn", "store_inbound"]),
        (
            "cases",
            case_services,
            ["CaseLink", "CaseFacts", "Match", "rank_candidates", "normalize_company"],
        ),
        (
            "decisions",
            decision_services,
            ["DecisionIn", "FlagIn", "decision_input_problems", "is_same_decision"],
        ),
    ],
)
def test_rule6_api_reexports_the_service_names(
    api_module: str, service_module: Any, names: list[str]
) -> None:
    module = importlib.import_module(f"mca_intake.api.{api_module}")
    for name in names:
        assert getattr(module, name) is getattr(service_module, name), name


# --- rule 7: one handler turns service errors into HTTP -------------------------------------


@db
class TestRule7HttpErrors:
    @pytest.mark.parametrize("path", ["/inbound/{id}", "/inbound/{id}/candidates", "/cases/{id}"])
    def test_rule7_unknown_records_are_404(self, client: TestClient, path: str) -> None:
        response = client.get(path.format(id=uuid.uuid4()))
        assert response.status_code == 404
        expected = CASE_NOT_FOUND if path.startswith("/cases") else ITEM_NOT_FOUND
        assert response.json() == {"detail": expected}

    def test_rule7_decision_errors_keep_their_texts_and_write_nothing(
        self, session: Session, client: TestClient
    ) -> None:
        open_case = str(seed_case(session, company_name=COMPANY))
        closed_case = str(seed_case(session, status="closed"))
        item_id = post_submission(client)
        decided = post_submission(client)
        http_decide(client, decided, decision_body("noise", ""))
        before = state_counts(session)

        cases: list[tuple[str, dict[str, Any], int, str]] = [
            (str(uuid.uuid4()), decision_body("link", open_case), 404, ITEM_NOT_FOUND),
            (item_id, decision_body("link", str(uuid.uuid4())), 404, CASE_NOT_FOUND),
            (item_id, decision_body("new_case", str(uuid.uuid4())), 404, CASE_NOT_FOUND),
            (item_id, decision_body("link", closed_case), 409, CASE_CLOSED),
            (decided, decision_body("link", open_case), 409, ANOTHER_DECISION),
        ]
        for target, body, code, text in cases:
            response = post_keyed(client, f"/inbound/{target}/decision", body)
            assert (response.status_code, response.json()) == (code, {"detail": text}), body
            assert delta(before, state_counts(session)) == {}, body
        item = stored_item(session, item_id)
        assert (item.decision, item.classification, item.case_id) == (None, None, None)
        assert stored_item(session, decided).decision == "noise"

        http_decide(client, item_id, decision_body("link", open_case))
        assert stored_item(session, item_id).decision == "link"

    @pytest.mark.parametrize(
        ("field", "text"), [("case_id", CASE_NOT_FOUND), ("inbound_item_id", ITEM_NOT_FOUND)]
    )
    def test_rule7_flag_on_unknown_record_is_404_and_writes_nothing(
        self, session: Session, client: TestClient, field: str, text: str
    ) -> None:
        other = "inbound_item_id" if field == "case_id" else "case_id"
        known = str(seed_email(session)) if other == "inbound_item_id" else str(seed_case(session))
        before = state_counts(session)
        body = flag_in(**{field: str(uuid.uuid4()), other: known})
        response = post_keyed(client, "/flags", body)
        assert (response.status_code, response.json()) == (404, {"detail": text})
        assert delta(before, state_counts(session)) == {}

    def test_rule7_taken_external_id_is_409_and_writes_nothing(
        self, session: Session, client: TestClient
    ) -> None:
        first = submission()
        factories.post_inbound(client, first)
        before = state_counts(session)
        clash = {**submission(), "external_id": first["external_id"]}
        response = client.post("/inbound", json=clash)
        assert (response.status_code, response.json()) == (409, {"detail": EXTERNAL_ID_TAKEN})
        assert delta(before, state_counts(session)) == {}
        assert client.post("/inbound", json=submission()).status_code == 201


@pytest.fixture
def raising_client(session: Session) -> Iterator[TestClient]:
    """The app with one extra route that writes a case and then raises the given error."""
    app = create_app()
    errors: dict[str, IntakeError] = {
        "not_found": NotFoundError("thing not found"),
        "conflict": ConflictError("thing conflicts"),
        "external_id": ExternalIdConflictError(EXTERNAL_ID_TAKEN),
        "invalid": ValidationFailed("an agent's link needs confidence >= 0.8"),
    }

    @app.post("/__raise/{name}")
    def raise_after_write(
        name: str, route_session: Annotated[Session, Depends(get_session)]
    ) -> None:
        route_session.add(Case(source="folder", status="in_progress", sender="x@example.com"))
        route_session.flush()
        raise errors[name]

    app.dependency_overrides[get_session] = lambda: session
    app.dependency_overrides[get_settings] = api_settings
    yield TestClient(app, headers=bearer(Role.HUMAN))
    app.dependency_overrides.clear()


@db
@pytest.mark.parametrize(
    ("name", "code", "detail"),
    [
        ("not_found", 404, "thing not found"),
        ("conflict", 409, "thing conflicts"),
        ("external_id", 409, EXTERNAL_ID_TAKEN),
        ("invalid", 422, "an agent's link needs confidence >= 0.8"),
    ],
)
def test_rule7_app_handler_maps_errors_and_rolls_back(
    session: Session, raising_client: TestClient, name: str, code: int, detail: str
) -> None:
    before = state_counts(session)
    response = raising_client.post(f"/__raise/{name}")
    assert (response.status_code, response.json()) == (code, {"detail": detail})
    assert delta(before, state_counts(session)) == {}


# --- rule 8: import boundaries --------------------------------------------------------------


@pytest.mark.parametrize("router", ROUTERS)
def test_rule8_router_imports_neither_sqlalchemy_nor_db(router: str) -> None:
    modules = imported_modules(PACKAGE / "api" / f"{router}.py")
    assert not imports_package(modules, "sqlalchemy")
    assert not imports_package(modules, "mca_intake.db")


def test_rule8_routers_contract_forbids_db_and_sqlalchemy() -> None:
    routers = {f"mca_intake.api.{name}" for name in ROUTERS}
    matching = [
        contract
        for contract in forbidden_contracts()
        if routers <= set(contract["source_modules"])
        and {"mca_intake.db", "sqlalchemy"} <= set(contract["forbidden_modules"])
    ]
    assert matching
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    top_level = pyproject["tool"]["importlinter"].get("include_external_packages") is True
    assert all(
        top_level or contract.get("include_external_packages") is True for contract in matching
    )


def test_rule8_services_contract_forbids_api_core_adapters() -> None:
    pairs = forbidden_pairs()
    for forbidden in ("mca_intake.api", "mca_intake.core", "mca_intake.adapters"):
        assert ("mca_intake.services", forbidden) in pairs, forbidden


@pytest.mark.parametrize(
    "source", ["mca_intake.core", "mca_intake.adapters", "mca_intake.db", "mca_intake.domain"]
)
def test_rule8_layers_may_not_import_services(source: str) -> None:
    assert (source, "mca_intake.services") in forbidden_pairs()


def test_rule8_services_do_not_import_api_core_adapters() -> None:
    for path in service_files():
        modules = imported_modules(path)
        for package in ("mca_intake.api", "mca_intake.core", "mca_intake.adapters", "fastapi"):
            assert not imports_package(modules, package), (path, package)


# --- rule 9: one door for events ------------------------------------------------------------


def _event_rows(session: Session) -> int:
    session.flush()
    return session.execute(select(func.count()).select_from(Event)).scalar_one()


def _decision_payload() -> DecisionPayload:
    return DecisionPayload(
        inbound_item_id=uuid.uuid4(),
        decision=DecisionKind.NOISE,
        decided_by=Role.FILTER,
        confidence=None,
        reason="auto-reply",
    )


@db
class TestRule9RecordEvent:
    def test_rule9_type_comes_from_the_payload_class(self, session: Session) -> None:
        case_id = seed_case(session)
        item_id = uuid.uuid4()
        payload = CaseCreatedPayload(
            inbound_item_id=item_id,
            decision=DecisionKind.NEW_CASE,
            decided_by=Role.AGENT,
            confidence=0.9,
            reason="new deal",
            previous_case_id=None,
        )
        event_services.record_event(session, case_id, payload)
        [event] = events_of_item(session, str(item_id))
        assert (event.type, event.case_id) == ("case_created", case_id)
        assert event.payload == payload.model_dump(mode="json")

    @pytest.mark.parametrize("event_type", [EventType.CASE_LINKED, EventType.NOISE_RECEIVED])
    def test_rule9_shared_payload_takes_the_given_type(
        self, session: Session, event_type: EventType
    ) -> None:
        payload = _decision_payload()
        event_services.record_event(session, None, payload, event_type=event_type)
        [event] = events_of_item(session, str(payload.inbound_item_id))
        assert (event.type, event.case_id) == (event_type.value, None)
        assert event.payload == payload.model_dump(mode="json")

    def test_rule9_shared_payload_without_type_is_refused(self, session: Session) -> None:
        before = _event_rows(session)
        with pytest.raises(ValueError):
            event_services.record_event(session, None, _decision_payload())
        assert not [obj for obj in session.new if isinstance(obj, Event)]
        assert _event_rows(session) == before

    @pytest.mark.parametrize(
        ("payload", "event_type"),
        [
            (
                InboundReceivedPayload(inbound_item_id=uuid.uuid4(), source="folder"),
                EventType.CASE_LINKED,
            ),
            (
                InboundReceivedPayload(inbound_item_id=uuid.uuid4(), source="folder"),
                EventType.FLAG_RAISED,
            ),
            (_decision_payload(), EventType.INBOUND_RECEIVED),
            (_decision_payload(), EventType.CASE_CREATED),
        ],
    )
    def test_rule9_mismatched_type_and_payload_is_refused(
        self, session: Session, payload: BaseModel, event_type: EventType
    ) -> None:
        before = _event_rows(session)
        with pytest.raises(ValueError):
            event_services.record_event(session, None, payload, event_type=event_type)
        assert not [obj for obj in session.new if isinstance(obj, Event)]
        assert _event_rows(session) == before


def test_rule9_only_the_events_service_builds_event_rows() -> None:
    events_module = SERVICES / "events.py"
    assert events_module.is_file()
    offenders: list[str] = []
    for path in sorted(PACKAGE.rglob("*.py")):
        if path == events_module:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call):
                continue
            func_node = node.func
            name = func_node.attr if isinstance(func_node, ast.Attribute) else None
            if isinstance(func_node, ast.Name):
                name = func_node.id
            if name == "Event":
                offenders.append(f"{path.relative_to(ROOT)}:{node.lineno}")
    assert offenders == []
