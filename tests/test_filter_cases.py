"""Acceptance tests: real intake emails of cases 1, 2 and 8 through the code filter.

Each test name starts with the rule id of the step's contract it checks (P1-P3, K1-K5).
Every email is copied unchanged from `tests/fixtures/case_NN/` into a temporary folder that
`FolderSource` reads; `run_filter` sends it through `IntakeApiClient` to the real API on the
test database. The agent does not exist yet, so the test records its decision on email 1.
"""

import shutil
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from exam.expected import Decision, Expected, load_expected
from factories import FIXTURES, bearer
from mca_intake.adapters.folder import FolderSource
from mca_intake.adapters.intake_api import IntakeApiClient
from mca_intake.core.filter import FilterResult, run_filter
from mca_intake.db.models import Event, InboundItemRecord, Outbox
from mca_intake.domain import Role

pytestmark = pytest.mark.db

CASE_1 = "case_01/01_submission.eml"
CASE_2 = "case_02/01_reply_with_statement.eml"
CASE_8 = "case_08/01_auto_reply.eml"
EMAIL_OF_CASE = {"01": CASE_1, "02": CASE_2, "08": CASE_8}
CASE_8_REASON = "Auto-Submitted: auto-replied; Precedence: bulk; X-Autoreply: yes"

Filter = Callable[..., list[FilterResult]]


def expected(case: str) -> Expected:
    return load_expected(FIXTURES / f"case_{case}" / "expected.json")


def copy_emails(folder: Path, *names: str) -> Path:
    """Copy fixture emails, byte for byte and under their own names, into a new folder."""
    folder.mkdir()
    for name in names:
        shutil.copyfile(FIXTURES / name, folder / Path(name).name)
    return folder


@pytest.fixture
def api(client_as: Callable[[Role], TestClient]) -> IntakeApiClient:
    """The filter's client of the API: it sends the filter's key."""
    return IntakeApiClient(client_as(Role.FILTER))


@pytest.fixture
def run(api: IntakeApiClient, tmp_path: Path) -> Filter:
    """Run the filter over a fresh temporary folder holding the given fixture emails."""
    count = 0

    def _run(*names: str) -> list[FilterResult]:
        nonlocal count
        count += 1
        return run_filter(FolderSource(copy_emails(tmp_path / f"run{count}", *names)), api)

    return _run


def stored(client: TestClient, item_id: uuid.UUID) -> dict[str, Any]:
    response = client.get(f"/inbound/{item_id}")
    assert response.status_code == 200
    result: dict[str, Any] = response.json()
    return result


def new_ids(client: TestClient) -> set[str]:
    response = client.get("/inbound/new", params={"limit": 500})
    assert response.status_code == 200
    return {entry["id"] for entry in response.json()}


def case_detail(client: TestClient, case_id: uuid.UUID) -> dict[str, Any]:
    response = client.get(f"/cases/{case_id}")
    assert response.status_code == 200
    result: dict[str, Any] = response.json()
    return result


def inbound_rows(session: Session) -> int:
    return session.scalar(select(func.count()).select_from(InboundItemRecord)) or 0


@pytest.fixture
def case_a(run: Filter, client: TestClient) -> uuid.UUID:
    """P2: email 1 through the filter, then the decision the agent would make, via the API."""
    (result,) = run(CASE_1)
    response = client.post(
        f"/inbound/{result.inbound_item_id}/decision",
        json={
            "kind": "new_case",
            "confidence": 0.95,
            "company": expected("01").decision.company,
        },
        headers=bearer(Role.AGENT),
    )
    assert response.status_code in (200, 201), response.text
    return uuid.UUID(response.json()["case_id"])


# --- Preparation ------------------------------------------------------------------------------


def test_p1_emails_are_copied_unchanged_and_fixtures_stay_as_they_are(
    run: Filter, tmp_path: Path
) -> None:
    before = {name: (FIXTURES / name).read_bytes() for name in EMAIL_OF_CASE.values()}
    run(*EMAIL_OF_CASE.values())
    copies = {p.name: p.read_bytes() for p in (tmp_path / "run1").iterdir()}
    assert copies == {Path(name).name: data for name, data in before.items()}
    assert {name: (FIXTURES / name).read_bytes() for name in before} == before


def test_p2_case_a_has_the_company_and_the_thread_of_email_1(
    case_a: uuid.UUID, client: TestClient
) -> None:
    detail = case_detail(client, case_a)
    assert detail["company_name"] == "Marbleton Deli Corp"
    thread_of_email_1 = expected("01").db.case_threads.added[0].thread_key
    assert thread_of_email_1 in {t["thread_key"] for t in detail["threads"]}


def test_p3_case_a_keeps_its_status_and_has_no_outbox(
    case_a: uuid.UUID, client: TestClient, session: Session
) -> None:
    """The step fills neither `outbox` nor `awaiting_client`: the thread alone finds the case."""
    detail = case_detail(client, case_a)
    assert detail["status"] != "awaiting_client"
    assert session.scalar(select(func.count()).select_from(Outbox)) == 0


# --- K1: email 1 on an empty database ---------------------------------------------------------


def test_k1_email_1_goes_to_the_agent_without_candidates_or_decision(
    run: Filter, client: TestClient
) -> None:
    (result,) = run(CASE_1)
    assert result.outcome == "agent"
    assert result.candidate_case_ids == ()
    assert client.get(f"/inbound/{result.inbound_item_id}/candidates").json() == []
    assert stored(client, result.inbound_item_id)["classification"] is None
    assert str(result.inbound_item_id) in new_ids(client)


# --- K2: email 8 after case A -----------------------------------------------------------------


def test_k2_email_8_is_noise_with_its_headers_in_email_order(
    case_a: uuid.UUID, run: Filter
) -> None:
    (result,) = run(CASE_8)
    assert result.outcome == "noise"
    assert result.reason == CASE_8_REASON


def test_k2_email_8_noise_is_recorded_by_the_filter_on_case_a(
    case_a: uuid.UUID, run: Filter, client: TestClient, session: Session
) -> None:
    (result,) = run(CASE_8)
    email = stored(client, result.inbound_item_id)
    assert email["classification"] == "noise"
    assert email["case_id"] == str(case_a)
    events = session.scalars(select(Event).where(Event.type == "noise_received")).all()
    assert [(e.case_id, e.payload.get("decided_by")) for e in events] == [(case_a, "filter")]
    assert events[0].payload.get("inbound_item_id") == str(result.inbound_item_id)


def test_k2_email_8_is_not_in_the_new_list(
    case_a: uuid.UUID, run: Filter, client: TestClient
) -> None:
    (result,) = run(CASE_8)
    assert str(result.inbound_item_id) not in new_ids(client)


def test_k2_email_8_does_not_change_the_status_of_case_a(
    case_a: uuid.UUID, run: Filter, client: TestClient
) -> None:
    status_before = case_detail(client, case_a)["status"]
    run(CASE_8)
    assert case_detail(client, case_a)["status"] == status_before


# --- K3: email 2 after case A -----------------------------------------------------------------


def test_k3_email_2_goes_to_the_agent_with_case_a_as_the_only_candidate(
    case_a: uuid.UUID, run: Filter, client: TestClient
) -> None:
    (result,) = run(CASE_2)
    assert result.outcome == "agent"
    assert result.candidate_case_ids == (case_a,)
    assert stored(client, result.inbound_item_id)["classification"] is None
    assert str(result.inbound_item_id) in new_ids(client)


def test_k3_email_2_does_not_change_case_a(
    case_a: uuid.UUID, run: Filter, client: TestClient
) -> None:
    detail_before = case_detail(client, case_a)
    run(CASE_2)
    assert case_detail(client, case_a) == detail_before


# --- K4: the same folder again ----------------------------------------------------------------


def test_k4_second_run_of_the_same_folder_gives_duplicate_and_agent_again(
    case_a: uuid.UUID, api: IntakeApiClient, tmp_path: Path
) -> None:
    folder = FolderSource(copy_emails(tmp_path / "cases_2_8", CASE_2, CASE_8))
    first = {r.external_id: r for r in run_filter(folder, api)}
    second = {r.external_id: r for r in run_filter(folder, api)}
    id_2 = expected("02").db.inbound_items.added[0].message_id_header
    id_8 = expected("08").db.inbound_items.added[0].message_id_header

    assert (first[id_8].outcome, second[id_8].outcome) == ("noise", "duplicate")
    assert second[id_8].inbound_item_id == first[id_8].inbound_item_id
    assert second[id_2].outcome == "agent"
    assert second[id_2].candidate_case_ids == (case_a,)
    assert second[id_2].inbound_item_id == first[id_2].inbound_item_id


def test_k4_second_run_adds_no_inbound_rows(
    case_a: uuid.UUID, api: IntakeApiClient, tmp_path: Path, session: Session
) -> None:
    folder = FolderSource(copy_emails(tmp_path / "cases_2_8", CASE_2, CASE_8))
    run_filter(folder, api)
    rows_after_first = inbound_rows(session)
    run_filter(folder, api)
    assert inbound_rows(session) == rows_after_first
    assert rows_after_first == 3


# --- K5: agreement with expected.json ---------------------------------------------------------


def outcome_for(decision: Decision) -> str:
    """The filter outcome that the case's expected decision means."""
    if decision.by == "filter" and decision.kind == "noise":
        return "noise"
    assert decision.by == "agent"
    return "agent"


@pytest.mark.parametrize("case", ["01", "02", "08"])
def test_k5_outcome_and_message_id_match_expected_json(
    case: str, request: pytest.FixtureRequest, run: Filter, client: TestClient
) -> None:
    if case != "01":
        request.getfixturevalue("case_a")
    (result,) = run(EMAIL_OF_CASE[case])
    data = expected(case)
    assert result.outcome == outcome_for(data.decision)
    (added,) = data.db.inbound_items.added
    assert stored(client, result.inbound_item_id)["message_id"] == added.message_id_header
