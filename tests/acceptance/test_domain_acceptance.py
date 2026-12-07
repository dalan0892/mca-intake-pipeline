"""Acceptance tests: the domain vocabulary `mca_intake.domain` and the schema of events.

Each test names the rule of the step's contract it checks (1-8) in its name or docstring.
Rule 6 (API answers unchanged) is the rest of the suite, run unmodified. Events are produced
through the HTTP API and every stored payload is checked against `EVENT_PAYLOADS`.
"""

import ast
import enum
import re
import tomllib
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from httpx import Response
from pydantic import TypeAdapter, ValidationError
from sqlalchemy import Connection, Engine, func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

import factories
from factories import bearer, seed_case
from mca_intake import domain
from mca_intake.db.models import Event

# Taken from the module object so the import block sorts the same whether or not
# `mca_intake/domain.py` exists in the working tree.
CaseStatus = domain.CaseStatus
DecisionKind = domain.DecisionKind
Role = domain.Role
FlagSeverity = domain.FlagSeverity
Classification = domain.Classification
OutboxStatus = domain.OutboxStatus
EventType = domain.EventType
CLOSED_CASE_STATUSES = domain.CLOSED_CASE_STATUSES
CONFIDENCE_THRESHOLD = domain.CONFIDENCE_THRESHOLD
EVENT_PAYLOADS = domain.EVENT_PAYLOADS

PREVIOUS_HEAD = "8d2e4f6a1c35"
"""The newest migration before this step; the step's migration sits on top of it."""

DECISION_FIELDS = {"inbound_item_id", "decision", "decided_by", "confidence", "reason"}
PAYLOAD_FIELDS: dict[str, list[set[str]]] = {
    "inbound_received": [{"inbound_item_id", "source"}],
    "case_created": [DECISION_FIELDS | {"previous_case_id"}],
    "case_linked": [DECISION_FIELDS],
    "noise_received": [DECISION_FIELDS],
    "flag_raised": [
        DECISION_FIELDS | {"flag_id", "kind", "severity_before"},
        {"flag_id", "inbound_item_id", "kind", "severity", "created_by"},
    ],
}
"""The payload keys each event type is written with; `flag_raised` has two shapes."""


# --- helpers -------------------------------------------------------------------------------


def _ids(value: object) -> str:
    if isinstance(value, type):
        return value.__name__
    return f"{len(value)}-values" if isinstance(value, set) else str(value)


def validate(event_type: str, payload: dict[str, Any]) -> object:
    """Validate a payload with the schema of its type; a model class or a union both work."""
    schema: Any = EVENT_PAYLOADS[EventType(event_type)]
    return TypeAdapter(schema).validate_python(payload)


def add_case(session: Session, *, status: str = "in_progress") -> str:
    return str(seed_case(session, status=status, company_name="Marbleton Deli Corp"))


def decide(client: TestClient, item_id: str, *, as_role: str, **body: Any) -> Response:
    """A decision sent with the key of `as_role`, its author."""
    response: Response = client.post(
        f"/inbound/{item_id}/decision", json=body, headers=bearer(Role(as_role))
    )
    return response


def flag_decision(case_id: str | None, **extra: Any) -> dict[str, Any]:
    """A flag decision by the agent; without `case_id` the flag has no case."""
    body: dict[str, Any] = {
        "kind": "flag",
        "as_role": "agent",
        "flag_kind": "company_mismatch",
        "classification": "reply",
    }
    if case_id is not None:
        body["case_id"] = case_id
    body.update(extra)
    return body


def raise_flag(client: TestClient, *, as_role: str = "agent", **fields: Any) -> Response:
    """`POST /flags` with the key of `as_role`, the author of the flag."""
    body: dict[str, Any] = {
        "case_id": None,
        "inbound_item_id": None,
        "kind": "company_mismatch",
        "severity": "soft",
        "reason": "first",
    }
    body.update(fields)
    response: Response = client.post("/flags", json=body, headers=bearer(Role(as_role)))
    return response


def last_event_id(session: Session) -> int:
    session.expire_all()
    return session.execute(select(func.coalesce(func.max(Event.id), 0))).scalar_one()


def events_after(session: Session, event_id: int) -> list[Event]:
    session.expire_all()
    return list(session.scalars(select(Event).where(Event.id > event_id).order_by(Event.id)))


def flag_decision_events(session: Session, after: int) -> list[Event]:
    return [
        e
        for e in events_after(session, after)
        if e.type == "flag_raised" and "severity_before" in e.payload
    ]


def check_literals(conn: Connection, table: str, name: str) -> set[str]:
    """The quoted values in the definition of one CHECK constraint of `table`."""
    definition = conn.execute(
        text(
            "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
            "WHERE conrelid = CAST(:table AS regclass) AND conname = :name AND contype = 'c'"
        ),
        {"table": table, "name": name},
    ).scalar_one_or_none()
    assert definition is not None, f"no CHECK {name} on {table}"
    return set(re.findall(r"'([^']*)'", definition))


def has_check(engine: Engine, table: str, name: str) -> bool:
    with engine.connect() as conn:
        found = conn.execute(
            text(
                "SELECT 1 FROM pg_constraint "
                "WHERE conrelid = CAST(:table AS regclass) AND conname = :name"
            ),
            {"table": table, "name": name},
        ).scalar_one_or_none()
    return found is not None


# --- rule 1: the values of the enums -------------------------------------------------------


ENUM_VALUES: list[tuple[type[enum.StrEnum], set[str]]] = [
    (
        CaseStatus,
        {"new", "in_progress", "complete", "awaiting_client", "needs_review", "closed"},
    ),
    (DecisionKind, {"link", "new_case", "noise", "flag"}),
    (Role, {"filter", "agent", "human"}),
    (FlagSeverity, {"soft", "hard"}),
    (Classification, {"new_application", "reply", "noise"}),
    (OutboxStatus, {"draft", "approved", "sent", "failed", "cancelled"}),
    (
        EventType,
        {"inbound_received", "case_created", "case_linked", "noise_received", "flag_raised"},
    ),
]


class TestRule1EnumValues:
    @pytest.mark.parametrize(("enum_type", "values"), ENUM_VALUES, ids=_ids)
    def test_rule1_enum_has_exactly_the_listed_values(
        self, enum_type: type[enum.StrEnum], values: set[str]
    ) -> None:
        assert issubclass(enum_type, enum.StrEnum)
        assert {member.value for member in enum_type} == values

    @pytest.mark.parametrize(("enum_type", "values"), ENUM_VALUES, ids=_ids)
    def test_rule1_member_is_its_string(
        self, enum_type: type[enum.StrEnum], values: set[str]
    ) -> None:
        for value in values:
            member = enum_type(value)
            assert member == value
            assert str(member) == value
            assert isinstance(member, str)

    def test_rule1_closed_case_statuses_are_complete_and_closed(self) -> None:
        assert isinstance(CLOSED_CASE_STATUSES, frozenset | tuple)
        assert all(isinstance(status, CaseStatus) for status in CLOSED_CASE_STATUSES)
        assert set(CLOSED_CASE_STATUSES) == {CaseStatus.COMPLETE, CaseStatus.CLOSED}
        assert len(CLOSED_CASE_STATUSES) == 2

    def test_rule1_confidence_threshold_is_0_8(self) -> None:
        assert pytest.approx(0.8) == CONFIDENCE_THRESHOLD

    def test_rule1_every_event_type_has_a_payload_schema(self) -> None:
        assert set(EVENT_PAYLOADS) == set(EventType)
        assert all(isinstance(key, EventType) for key in EVENT_PAYLOADS)

    def test_rule1_enums_serialize_as_plain_strings_in_json(self) -> None:
        assert TypeAdapter(list[DecisionKind]).dump_json([DecisionKind.NEW_CASE]) == (
            b'["new_case"]'
        )


# --- rule 2: CHECK constraints allow exactly the enum values -------------------------------


CHECKS: list[tuple[str, str, type[enum.StrEnum]]] = [
    ("cases", "ck_cases_status", CaseStatus),
    ("inbound_items", "ck_inbound_items_decision", DecisionKind),
    ("case_flags", "ck_case_flags_severity", FlagSeverity),
    ("case_flags", "ck_case_flags_created_by", Role),
    ("outbox", "ck_outbox_status", OutboxStatus),
    ("events", "ck_events_type", EventType),
]


@pytest.mark.db
class TestRule2CheckConstraints:
    @pytest.mark.parametrize(("table", "name", "enum_type"), CHECKS, ids=_ids)
    def test_rule2_check_allows_exactly_the_enum_values(
        self, db_conn: Connection, table: str, name: str, enum_type: type[enum.StrEnum]
    ) -> None:
        assert check_literals(db_conn, table, name) == {member.value for member in enum_type}

    def test_rule2_every_event_type_is_accepted_by_the_database(self, db_conn: Connection) -> None:
        for event_type in EventType:
            with db_conn.begin_nested():
                db_conn.execute(
                    text("INSERT INTO events (type, payload) VALUES (:type, '{}')"),
                    {"type": event_type.value},
                )

    @pytest.mark.parametrize("status", [s.value for s in CaseStatus])
    def test_rule2_every_case_status_is_accepted(self, session: Session, status: str) -> None:
        add_case(session, status=status)

    def test_rule2_foreign_case_status_is_refused(self, db_conn: Connection) -> None:
        with pytest.raises(IntegrityError, match="ck_cases_status"), db_conn.begin_nested():
            db_conn.execute(
                text(
                    "INSERT INTO cases (id, source, status, sender) "
                    "VALUES (gen_random_uuid(), 'folder', 'archived', 'm@x')"
                )
            )


# --- rule 3: an event type outside EventType is refused ------------------------------------


@pytest.mark.db
class TestRule3EventTypeCheck:
    @pytest.mark.parametrize("event_type", ["case_merged", "Case_Created", "", "flag-raised"])
    def test_rule3_foreign_event_type_is_refused(
        self, db_conn: Connection, event_type: str
    ) -> None:
        with pytest.raises(IntegrityError, match="ck_events_type"), db_conn.begin_nested():
            db_conn.execute(
                text("INSERT INTO events (type, payload) VALUES (:type, '{}')"),
                {"type": event_type},
            )

    def test_rule3_foreign_event_type_through_the_model_is_refused(self, session: Session) -> None:
        session.add(Event(type="email_sent", payload={}))
        with pytest.raises(IntegrityError, match="ck_events_type"):
            session.flush()
        session.rollback()


# --- rule 4: every event the API writes matches its schema ---------------------------------


@pytest.fixture
def scenario(client: TestClient, session: Session) -> Iterator[list[Event]]:
    """Every kind of event through the API: intake, the four decisions and `POST /flags`."""
    start = last_event_id(session)
    old_case = add_case(session)
    link_case = add_case(session)

    created = factories.post_email(client)
    response = decide(client, created, kind="new_case", as_role="human", company="A")
    assert response.status_code == 201, response.text
    created_agent = factories.post_email(client)
    response = decide(
        client,
        created_agent,
        kind="new_case",
        as_role="agent",
        company="B",
        confidence=0.9,
        reason="new company",
        previous_case_id=old_case,
    )
    assert response.status_code == 201, response.text
    linked = factories.post_email(client)
    response = decide(client, linked, kind="link", as_role="human", case_id=link_case)
    assert response.status_code == 201, response.text
    noise = factories.post_email(client)
    response = decide(client, noise, kind="noise", as_role="filter", reason="auto-reply")
    assert response.status_code == 201, response.text
    flagged = factories.post_email(client)
    response = decide(client, flagged, **flag_decision(link_case, confidence=0.5, reason="?"))
    assert response.status_code == 201, response.text
    unlinked_flag = factories.post_email(client)
    response = decide(client, unlinked_flag, **flag_decision(None))
    assert response.status_code == 201, response.text
    response = raise_flag(client, case_id=link_case, kind="missing_statement")
    assert response.status_code == 201, response.text
    response = raise_flag(client, inbound_item_id=noise, kind="other", as_role="human")
    assert response.status_code == 201, response.text

    yield events_after(session, start)


@pytest.mark.db
class TestRule4EventSchema:
    def test_rule4_scenario_writes_every_event_type(self, scenario: list[Event]) -> None:
        assert {event.type for event in scenario} == {t.value for t in EventType}
        assert len(scenario) == 6 + 6 + 2

    def test_rule4_every_event_validates_against_its_schema(self, scenario: list[Event]) -> None:
        for event in scenario:
            try:
                validate(event.type, event.payload)
            except ValidationError as err:  # pragma: no cover - the failure message
                pytest.fail(f"{event.type} payload {event.payload!r} fails its schema: {err}")

    def test_rule4_every_event_has_exactly_the_listed_fields(self, scenario: list[Event]) -> None:
        for event in scenario:
            assert set(event.payload) in PAYLOAD_FIELDS[event.type], (event.type, event.payload)

    def test_rule4_both_shapes_of_flag_raised_are_written(self, scenario: list[Event]) -> None:
        shapes = {frozenset(e.payload) for e in scenario if e.type == "flag_raised"}
        assert shapes == {frozenset(fields) for fields in PAYLOAD_FIELDS["flag_raised"]}

    def test_rule4_schema_refuses_an_extra_field(self, scenario: list[Event]) -> None:
        for event in scenario:
            with pytest.raises(ValidationError):
                validate(event.type, {**event.payload, "unexpected": "x"})

    def test_rule4_schema_refuses_a_missing_field(self, scenario: list[Event]) -> None:
        for event in scenario:
            for field in ("inbound_item_id", "flag_id", "decision", "source"):
                if field in event.payload:
                    payload = {k: v for k, v in event.payload.items() if k != field}
                    with pytest.raises(ValidationError):
                        validate(event.type, payload)

    def test_rule4_decision_payload_carries_enum_strings(self, scenario: list[Event]) -> None:
        for event in scenario:
            if "decision" in event.payload:
                assert event.payload["decision"] in {k.value for k in DecisionKind}
                assert event.payload["decided_by"] in {r.value for r in Role}
            if "created_by" in event.payload:
                assert event.payload["created_by"] in {r.value for r in Role}
                assert event.payload["severity"] in {s.value for s in FlagSeverity}


# --- rule 5: severity_before of a flag decision --------------------------------------------


@pytest.mark.db
class TestRule5SeverityBefore:
    def test_rule5_new_flag_has_severity_before_null(
        self, client: TestClient, session: Session
    ) -> None:
        case_id = add_case(session)
        item_id = factories.post_email(client)
        start = last_event_id(session)
        assert decide(client, item_id, **flag_decision(case_id)).status_code == 201
        [event] = flag_decision_events(session, start)
        assert event.payload["severity_before"] is None
        validate(event.type, event.payload)

    def test_rule5_new_flag_without_case_has_severity_before_null(
        self, client: TestClient, session: Session
    ) -> None:
        item_id = factories.post_email(client)
        start = last_event_id(session)
        assert decide(client, item_id, **flag_decision(None)).status_code == 201
        [event] = flag_decision_events(session, start)
        assert event.payload["severity_before"] is None

    @pytest.mark.parametrize("severity", ["soft", "hard"])
    def test_rule5_found_open_flag_reports_its_severity_before(
        self, client: TestClient, session: Session, severity: str
    ) -> None:
        case_id = add_case(session)
        item_id = factories.post_email(client)
        existing = raise_flag(client, case_id=case_id, inbound_item_id=item_id, severity=severity)
        assert existing.status_code == 201, existing.text
        start = last_event_id(session)

        response = decide(client, item_id, **flag_decision(case_id))

        assert response.status_code == 201, response.text
        assert response.json()["flag_id"] == existing.json()["id"]
        [event] = flag_decision_events(session, start)
        assert event.payload["severity_before"] == severity
        assert event.payload["flag_id"] == existing.json()["id"]
        validate(event.type, event.payload)

    @pytest.mark.parametrize("severity", [None, "soft", "hard"])
    def test_rule5_repeated_flag_decision_writes_no_new_event(
        self, client: TestClient, session: Session, severity: str | None
    ) -> None:
        case_id = add_case(session)
        item_id = factories.post_email(client)
        if severity is not None:
            raise_flag(client, case_id=case_id, inbound_item_id=item_id, severity=severity)
        first = decide(client, item_id, **flag_decision(case_id))
        assert first.status_code == 201, first.text
        start = last_event_id(session)

        second = decide(client, item_id, **flag_decision(case_id))

        assert second.status_code == 200, second.text
        assert second.json()["duplicate"] is True
        assert events_after(session, start) == []

    def test_rule5_schema_refuses_an_unknown_severity_before(
        self, client: TestClient, session: Session
    ) -> None:
        case_id = add_case(session)
        item_id = factories.post_email(client)
        start = last_event_id(session)
        decide(client, item_id, **flag_decision(case_id))
        [event] = flag_decision_events(session, start)
        for value in ("medium", "SOFT", 1):
            with pytest.raises(ValidationError):
                validate(event.type, {**event.payload, "severity_before": value})
        for value in ("soft", "hard", None):
            validate(event.type, {**event.payload, "severity_before": value})


# --- rule 7: the migration is reversible ---------------------------------------------------


@pytest.mark.db
def test_rule7_downgrade_drops_the_event_type_check_and_upgrade_restores_it(
    migrated_engine: Engine, alembic_config: Config
) -> None:
    assert has_check(migrated_engine, "events", "ck_events_type")
    try:
        command.downgrade(alembic_config, PREVIOUS_HEAD)
        assert not has_check(migrated_engine, "events", "ck_events_type")
    finally:
        command.upgrade(alembic_config, "head")
    assert has_check(migrated_engine, "events", "ck_events_type")


# --- rule 8: domain imports nothing from the package ---------------------------------------


def _imported_modules(source: Path) -> list[tuple[str, int]]:
    """Every module `source` imports, with the relative level of `from` imports."""
    tree = ast.parse(source.read_text(encoding="utf-8"))
    found: list[tuple[str, int]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.extend((alias.name, 0) for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            found.append((node.module or "", node.level))
    return found


def test_rule8_domain_imports_nothing_from_the_package() -> None:
    assert domain.__file__ is not None
    imports = _imported_modules(Path(domain.__file__))
    assert imports, "domain.py should at least import enum and pydantic"
    for module, level in imports:
        assert level == 0, f"relative import from {module!r}"
        assert module.split(".")[0] != "mca_intake", f"domain imports {module}"


def test_rule8_import_linter_contract_forbids_domain_to_depend_on_layers() -> None:
    pyproject = Path(__file__).resolve().parents[2] / "pyproject.toml"
    contracts = tomllib.loads(pyproject.read_text(encoding="utf-8"))["tool"]["importlinter"][
        "contracts"
    ]
    layers = {"mca_intake.api", "mca_intake.db", "mca_intake.core", "mca_intake.adapters"}
    assert any(
        contract.get("type") == "forbidden"
        and "mca_intake.domain" in contract.get("source_modules", [])
        and layers <= set(contract.get("forbidden_modules", []))
        for contract in contracts
    )


def test_rule8_domain_is_a_single_module() -> None:
    """The vocabulary is one module, `mca_intake/domain.py`, not a package."""
    assert Path(str(domain.__file__)).name == "domain.py"
