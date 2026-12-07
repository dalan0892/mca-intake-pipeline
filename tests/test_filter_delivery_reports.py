"""Acceptance tests: a delivery report without `report-type` is not noise (rule N4).

Test names start with the rule they check (`n4a`, `n4b`, `n4c`, or `n4` for the rest) and
carry the number of the spec's test list where there is one. Every email is synthetic and built
here byte for byte, with `.example` domains and fixed ids and dates. It goes through the whole
path that exists: `FolderSource` -> `run_filter` -> `IntakeApiClient` -> API -> PostgreSQL.
Each report carries `Auto-Submitted: auto-replied`, so without rule N4 it would be noise.
"""

import shutil
from collections.abc import Callable
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from factories import FIXTURES, bearer
from mca_intake.adapters.folder import FolderSource
from mca_intake.adapters.intake_api import IntakeApiClient
from mca_intake.core.filter import FilterResult, run_filter
from mca_intake.domain import Role

pytestmark = pytest.mark.db

AUTO_REPLY_REASON = "Auto-Submitted: auto-replied"

TEXT_PART = """\
Content-Type: text/plain; charset="us-ascii"

This is the mail system at host mx.harborline.example.
Your message could not be delivered to one or more recipients.
"""

DELIVERY_STATUS_PART = """\
Content-Type: {ds_type}

Reporting-MTA: dns; mx.harborline.example
Arrival-Date: Wed, 02 Dec 2026 09:05:40 -0500

Final-Recipient: rfc822; mike@summitbridge.example
Original-Recipient: rfc822;mike@summitbridge.example
Action: failed
Status: 5.1.1
Diagnostic-Code: smtp; 550 5.1.1 user unknown
"""

DISPOSITION_PART = """\
Content-Type: message/disposition-notification

Reporting-UA: mail.summitbridge.example
Final-Recipient: rfc822; mike@summitbridge.example
Original-Message-ID: <request-1@harborline.example>
Disposition: automatic-action/MDN-sent-automatically; displayed
"""

HEADERS_PART = """\
Content-Type: text/rfc822-headers

From: submissions@harborline.example
To: mike@summitbridge.example
Subject: Documents needed for your application
Message-ID: <request-1@harborline.example>
"""


def multipart(content_type: str, boundary: str, *parts: str) -> str:
    """A multipart body: `Content-Type` line, a blank line, then the parts in order."""
    body = "".join(f"--{boundary}\n{part}\n" for part in parts)
    return f"Content-Type: {content_type}\n\n{body}--{boundary}--\n"


def report_email(number: int, entity: str) -> bytes:
    """A whole email whose top-level `Content-Type` and body are `entity`."""
    head = (
        "From: Mail Delivery System <MAILER-DAEMON@mx.harborline.example>\n"
        "To: submissions@harborline.example\n"
        "Subject: Undelivered Mail Returned to Sender\n"
        "Date: Wed, 02 Dec 2026 09:05:44 -0500\n"
        f"Message-ID: <report-{number}@mx.harborline.example>\n"
        "Auto-Submitted: auto-replied\n"
        "MIME-Version: 1.0\n"
    )
    return (head + entity).replace("\n", "\r\n").encode("ascii")


def delivery_status(ds_type: str = "message/delivery-status") -> str:
    return DELIVERY_STATUS_PART.format(ds_type=ds_type)


def report(report_params: str, *parts: str, report_type: str = "multipart/report") -> str:
    return multipart(f'{report_type}; {report_params}boundary="rpt"', "rpt", *parts)


@pytest.fixture
def api(client_as: Callable[[Role], TestClient]) -> IntakeApiClient:
    """The filter's client of the API: it sends the filter's key."""
    return IntakeApiClient(client_as(Role.FILTER))


def run_one(api: IntakeApiClient, folder: Path, raw: bytes) -> FilterResult:
    """Put one email in a new folder and run the filter over it."""
    folder.mkdir()
    (folder / "01_report.eml").write_bytes(raw)
    (result,) = run_filter(FolderSource(folder), api)
    return result


def stored_classification(client: TestClient, result: FilterResult) -> object:
    response = client.get(f"/inbound/{result.inbound_item_id}")
    assert response.status_code == 200
    return response.json()["classification"]


def assert_goes_to_agent(client: TestClient, result: FilterResult) -> None:
    assert result.outcome == "agent"
    assert stored_classification(client, result) is None
    new = client.get("/inbound/new", params={"limit": 500}).json()
    assert str(result.inbound_item_id) in {entry["id"] for entry in new}


def assert_noise(client: TestClient, result: FilterResult) -> None:
    assert result.outcome == "noise"
    assert result.reason == AUTO_REPLY_REASON
    assert stored_classification(client, result) == "noise"


# --- (a) report-type=delivery-status, as before -----------------------------------------------


def test_n4a_report_with_delivery_status_report_type_goes_to_agent(
    api: IntakeApiClient, client: TestClient, tmp_path: Path
) -> None:
    raw = report_email(
        1, report("report-type=delivery-status; ", TEXT_PART, delivery_status(), HEADERS_PART)
    )
    assert_goes_to_agent(client, run_one(api, tmp_path / "a", raw))


# --- (b) multipart/report without report-type, with a delivery-status part (spec test 1) ------


def test_n4b_1_report_without_report_type_but_with_delivery_status_part_goes_to_agent(
    api: IntakeApiClient, client: TestClient, tmp_path: Path
) -> None:
    raw = report_email(2, report("", TEXT_PART, delivery_status(), HEADERS_PART))
    assert_goes_to_agent(client, run_one(api, tmp_path / "b", raw))


# --- (c) any multipart with a delivery-status part, found recursively (spec test 2) -----------


def test_n4c_2_mixed_with_delivery_status_part_goes_to_agent(
    api: IntakeApiClient, client: TestClient, tmp_path: Path
) -> None:
    raw = report_email(
        3,
        multipart('multipart/mixed; boundary="mix"', "mix", TEXT_PART, delivery_status()),
    )
    assert_goes_to_agent(client, run_one(api, tmp_path / "c", raw))


def test_n4c_2_delivery_status_part_nested_two_levels_deep_goes_to_agent(
    api: IntakeApiClient, client: TestClient, tmp_path: Path
) -> None:
    """Parts are searched recursively: the delivery-status part sits in an inner multipart."""
    inner = multipart('multipart/mixed; boundary="inner"', "inner", delivery_status(), HEADERS_PART)
    raw = report_email(4, multipart('multipart/mixed; boundary="outer"', "outer", TEXT_PART, inner))
    assert_goes_to_agent(client, run_one(api, tmp_path / "c2", raw))


def test_n4c_2_alternative_with_delivery_status_part_goes_to_agent(
    api: IntakeApiClient, client: TestClient, tmp_path: Path
) -> None:
    """Any top-level multipart counts, not only mixed."""
    raw = report_email(
        5,
        multipart('multipart/alternative; boundary="alt"', "alt", TEXT_PART, delivery_status()),
    )
    assert_goes_to_agent(client, run_one(api, tmp_path / "c3", raw))


# --- read receipts are not delivery reports (spec test 3) -------------------------------------


def test_n4_3_read_receipt_report_stays_noise(
    api: IntakeApiClient, client: TestClient, tmp_path: Path
) -> None:
    raw = report_email(
        6,
        report("report-type=disposition-notification; ", TEXT_PART, DISPOSITION_PART),
    )
    assert_noise(client, run_one(api, tmp_path / "mdn", raw))


# --- a report without report-type and without a delivery-status part (spec test 4) ------------


def test_n4_4_report_without_report_type_or_delivery_status_part_stays_noise(
    api: IntakeApiClient, client: TestClient, tmp_path: Path
) -> None:
    raw = report_email(7, report("", TEXT_PART, HEADERS_PART))
    assert_noise(client, run_one(api, tmp_path / "plain", raw))


def test_n4_4_mixed_without_delivery_status_part_stays_noise(
    api: IntakeApiClient, client: TestClient, tmp_path: Path
) -> None:
    raw = report_email(8, multipart('multipart/mixed; boundary="mix"', "mix", TEXT_PART))
    assert_noise(client, run_one(api, tmp_path / "mixed", raw))


# --- case of types and parameters does not matter (spec test 5) -------------------------------


@pytest.mark.parametrize(
    "variant",
    [
        (9, "multipart/report", "REPORT-TYPE=Delivery-Status; ", "message/delivery-status"),
        (10, "Multipart/Report", 'Report-Type="DELIVERY-STATUS"; ', "message/delivery-status"),
        (11, "MULTIPART/REPORT", "", "Message/Delivery-Status"),
        (12, "multipart/report", "", "MESSAGE/DELIVERY-STATUS"),
    ],
    ids=["param-upper", "type-and-quoted-value", "no-report-type-upper", "part-type-upper"],
)
def test_n4_5_case_of_type_and_parameter_does_not_matter(
    variant: tuple[int, str, str, str], api: IntakeApiClient, client: TestClient, tmp_path: Path
) -> None:
    """Each variant: email number, top-level type, its parameters, the part's type."""
    number, report_type, params, ds_type = variant
    raw = report_email(
        number,
        report(params, TEXT_PART, delivery_status(ds_type), report_type=report_type),
    )
    assert_goes_to_agent(client, run_one(api, tmp_path / f"case{number}", raw))


def test_n4_5_mixed_with_upper_case_delivery_status_part_goes_to_agent(
    api: IntakeApiClient, client: TestClient, tmp_path: Path
) -> None:
    raw = report_email(
        13,
        multipart(
            'MULTIPART/MIXED; boundary="mix"',
            "mix",
            TEXT_PART,
            delivery_status("Message/Delivery-Status"),
        ),
    )
    assert_goes_to_agent(client, run_one(api, tmp_path / "mixed-upper", raw))


# --- regression: real cases 1, 2 and 8 (spec test 6) ------------------------------------------


def test_n4_6_cases_1_2_and_8_keep_their_outcomes(
    api: IntakeApiClient, client: TestClient, tmp_path: Path
) -> None:
    """Case 1 goes to the agent; after its case exists, 8 is noise and 2 goes to the agent."""

    def run_fixture(folder: str, name: str) -> FilterResult:
        target = tmp_path / folder
        target.mkdir()
        shutil.copyfile(FIXTURES / name, target / Path(name).name)
        (result,) = run_filter(FolderSource(target), api)
        return result

    first = run_fixture("one", "case_01/01_submission.eml")
    assert first.outcome == "agent"
    decision = client.post(
        f"/inbound/{first.inbound_item_id}/decision",
        json={
            "kind": "new_case",
            "confidence": 0.95,
            "company": "Marbleton Deli Corp",
        },
        headers=bearer(Role.AGENT),
    )
    assert decision.status_code in (200, 201), decision.text
    auto_reply = run_fixture("eight", "case_08/01_auto_reply.eml")
    reply = run_fixture("two", "case_02/01_reply_with_statement.eml")

    assert auto_reply.outcome == "noise"
    assert auto_reply.reason == "Auto-Submitted: auto-replied; Precedence: bulk; X-Autoreply: yes"
    assert reply.outcome == "agent"
    assert reply.candidate_case_ids == (auto_reply.candidate_case_ids[0],)
