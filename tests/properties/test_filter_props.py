"""Properties of the code filter: what makes an email noise, and that a re-run changes nothing.

`noise_reason` is pure and runs on generated items. The re-run property runs `run_filter` twice
against the real API on the test database, each example in its own rolled-back transaction.
"""

import random
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest
from hypothesis import event, example, given, settings
from hypothesis import strategies as st
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from mca_intake.adapters.base import Attachment, InboundItem
from mca_intake.adapters.intake_api import IntakeApiClient
from mca_intake.core.filter import REASON_LIMIT, noise_reason, run_filter
from mca_intake.db.models import Case, CaseFlag, CaseThread, Event, InboundItemRecord
from mca_intake.domain import Role
from properties.api import api_on_rollback
from properties.emails import SIGNAL_HEADERS

T0 = datetime(2026, 12, 1, 15, 0, tzinfo=UTC)
SIGNAL_NAMES = {name.lower() for name in SIGNAL_HEADERS}
NOT_A_SIGN = {"content-type", *SIGNAL_NAMES}
REPORT_TYPE = "multipart/report; report-type=delivery-status"

_VALUE = st.text(
    alphabet=st.characters(codec="utf-8", exclude_categories=["Cs", "Cc"]), max_size=30
)
_SIGNAL_VALUE = st.one_of(
    st.sampled_from(
        ["auto-replied", "auto-generated", "no", " No ", "bulk", "list", "junk", "auto_reply", ""]
    ),
    _VALUE,
)
_RECASE: list[Callable[[str], str]] = [str, str.lower, str.upper]
_NAME_CASE = st.sampled_from(_RECASE)


@st.composite
def signal_header(draw: st.DrawFn) -> tuple[str, str]:
    name = draw(st.sampled_from(SIGNAL_HEADERS))
    return draw(_NAME_CASE)(name), draw(_SIGNAL_VALUE)


@st.composite
def plain_header(draw: st.DrawFn) -> tuple[str, str]:
    """A header that is not a noise sign: never an auto-reply, mailing or report header."""
    name = draw(
        st.one_of(
            st.sampled_from(["From", "To", "Subject", "Received", "X-Mailer", "Reply-To"]),
            st.text(alphabet="abcdefghijklmnopqrstuvwxyz-", min_size=1, max_size=12).map(
                lambda t: "X-" + t
            ),
        ).filter(lambda n: n.lower() not in NOT_A_SIGN)
    )
    return name, draw(_VALUE)


@st.composite
def headers(draw: st.DrawFn) -> list[tuple[str, str]]:
    mixed = st.one_of(signal_header(), plain_header())
    return draw(st.lists(mixed, max_size=10))


ATTACHMENT = Attachment("statement.pdf", "application/pdf", b"%PDF-1.7")


def item(
    top: list[tuple[str, str]],
    *,
    attachments: tuple[Attachment, ...] = (),
    part_types: tuple[str, ...] = ("text/plain",),
) -> InboundItem:
    own_id = "<p@x.example>"
    return InboundItem(
        source="folder",
        external_id=own_id,
        sender="someone@x.example",
        received_at=T0,
        thread_key=own_id,
        attachments=attachments,
        message_id=own_id,
        headers=tuple(top),
        part_types=part_types,
    )


@given(headers(), st.booleans())
def test_email_with_an_attachment_is_never_noise(top: list[tuple[str, str]], cand: bool) -> None:
    assert noise_reason(item(top, attachments=(ATTACHMENT,)), has_candidate=cand) is None


@given(headers(), st.booleans(), st.sampled_from(["top", "nested", "header"]))
def test_delivery_report_is_never_noise(top: list[tuple[str, str]], cand: bool, shape: str) -> None:
    if shape == "header":
        report = item([*top, ("Content-Type", REPORT_TYPE)], part_types=("multipart/report",))
    elif shape == "top":
        report = item(top, part_types=("multipart/report", "text/plain", "message/delivery-status"))
    else:
        parts = ("multipart/mixed", "multipart/related", "message/delivery-status")
        report = item(top, part_types=parts)
    assert noise_reason(report, has_candidate=cand) is None


@given(headers(), st.booleans())
def test_reason_fits_the_api_limit(top: list[tuple[str, str]], cand: bool) -> None:
    long_top = [(name, value * 200) for name, value in top]
    for candidate in (top, long_top):
        reason = noise_reason(item(candidate), has_candidate=cand)
        assert reason is None or 0 < len(reason) <= REASON_LIMIT


@given(headers(), st.booleans())
def test_noise_needs_a_sign_header(top: list[tuple[str, str]], cand: bool) -> None:
    reason = noise_reason(item(top), has_candidate=cand)
    signs = [h for h in top if h[0].lower() in SIGNAL_NAMES]
    if reason is not None:
        assert any(reason.startswith(f"{name}: ") for name, _ in signs)


@given(headers(), st.lists(plain_header(), max_size=5), st.booleans(), st.randoms())
def test_plain_headers_and_their_order_do_not_change_the_decision(
    top: list[tuple[str, str]],
    extra: list[tuple[str, str]],
    cand: bool,
    rnd: random.Random,
) -> None:
    signs = [h for h in top if h[0].lower() in SIGNAL_NAMES]
    plain = [h for h in top if h[0].lower() not in SIGNAL_NAMES] + extra
    rnd.shuffle(plain)
    mixed = list(signs)
    for header in plain:
        mixed.insert(rnd.randint(0, len(mixed)), header)
    assert noise_reason(item(mixed), has_candidate=cand) == noise_reason(
        item(top), has_candidate=cand
    )


@given(headers())
def test_a_candidate_case_only_takes_noise_away(top: list[tuple[str, str]]) -> None:
    with_case = noise_reason(item(top), has_candidate=True)
    without_case = noise_reason(item(top), has_candidate=False)
    if with_case is not None:
        assert without_case == with_case


@given(headers(), st.booleans(), _NAME_CASE)
def test_header_name_case_does_not_change_whether_it_is_noise(
    top: list[tuple[str, str]], cand: bool, case: Callable[[str], str]
) -> None:
    recased = [(case(name), value) for name, value in top]
    original = noise_reason(item(top), has_candidate=cand)
    assert (noise_reason(item(recased), has_candidate=cand) is None) == (original is None)


# --- re-run on the real API ----------------------------------------------------------------

THREAD_OF_CASE = "<thread-0@x.example>"


@st.composite
def stored_email(draw: st.DrawFn) -> InboundItem:
    """A contract-valid email from a small pool of ids, so copies and shared threads occur."""
    number = draw(st.integers(0, 5))
    own_id = f"<m{number}@x.example>"
    references = tuple(
        draw(st.lists(st.sampled_from([THREAD_OF_CASE, "<thread-1@x.example>"]), max_size=2))
    )
    references = tuple(dict.fromkeys(references))
    top = draw(headers())
    with_file = draw(st.booleans())
    return InboundItem(
        source="folder",
        external_id=own_id,
        sender="someone@x.example",
        received_at=T0,
        subject=draw(_VALUE),
        thread_key=references[0] if references else own_id,
        attachments=(ATTACHMENT,) if with_file else (),
        message_id=own_id,
        references=references,
        headers=tuple(top),
        part_types=("text/plain",),
    )


class ListSource:
    name = "folder"

    def __init__(self, items: list[InboundItem]) -> None:
        self._items = items

    def fetch_new(self) -> Iterator[InboundItem]:
        return iter(self._items)


def counts(session: Session) -> dict[str, int]:
    tables = {"items": InboundItemRecord, "cases": Case, "flags": CaseFlag, "events": Event}
    return {
        name: session.scalar(select(func.count()).select_from(table)) or 0
        for name, table in tables.items()
    }


def decisions(session: Session) -> dict[str, tuple[str | None, str | None, uuid.UUID | None]]:
    rows = session.execute(
        select(
            InboundItemRecord.external_id,
            InboundItemRecord.decision,
            InboundItemRecord.classification,
            InboundItemRecord.case_id,
        )
    )
    return {external_id: (kind, label, case_id) for external_id, kind, label, case_id in rows}


@contextmanager
def filter_api(
    engine: Engine, blob_dir: Path, *, with_case: bool
) -> Iterator[tuple[Session, IntakeApiClient]]:
    """The real API, called with the filter's key on a rolled-back transaction.

    A case on `THREAD_OF_CASE` is seeded if asked; uploaded files go to `blob_dir`.
    """
    with api_on_rollback(engine, Role.FILTER, blob_dir) as (session, client):
        if with_case:
            case = Case(source="folder", company_name="Marbleton Deli")
            session.add(case)
            session.flush()
            session.add(CaseThread(case_id=case.id, source="folder", thread_key=THREAD_OF_CASE))
            session.commit()  # a refused request rolls its session back: keep the seed apart
        yield session, IntakeApiClient(client)


@pytest.mark.db
@settings(max_examples=40)
@given(st.lists(stored_email(), min_size=1, max_size=6), st.booleans())
def test_rerun_of_the_filter_creates_nothing_and_changes_no_decision(
    migrated_engine: Engine, session_blob_dir: Path, emails: list[InboundItem], with_case: bool
) -> None:
    with filter_api(migrated_engine, session_blob_dir, with_case=with_case) as (session, api):
        first = run_filter(ListSource(emails), api)
        after_first = (counts(session), decisions(session))
        second = run_filter(ListSource(emails), api)
        assert (counts(session), decisions(session)) == after_first
    event(f"outcomes of the first run: {sorted({r.outcome for r in first})}")
    assert [r.inbound_item_id for r in second] == [r.inbound_item_id for r in first]
    final = {r.inbound_item_id: r.outcome for r in first}
    for again in second:
        expected = "duplicate" if final[again.inbound_item_id] != "agent" else "agent"
        assert again.outcome == expected


@pytest.mark.db
@settings(max_examples=25)
@given(stored_email(), signal_header(), st.booleans())
@example(
    replace(
        item([]),
        external_id="<m0@x.example>",
        message_id="<m0@x.example>",
        thread_key="<m0@x.example>",
    ),
    ("X-Autoreply", "yes"),
    False,
)
def test_a_later_copy_never_makes_an_email_for_the_agent_noise(
    migrated_engine: Engine,
    session_blob_dir: Path,
    email: InboundItem,
    sign: tuple[str, str],
    with_case: bool,
) -> None:
    copy = replace(email, headers=(*email.headers, sign), attachments=())
    with filter_api(migrated_engine, session_blob_dir, with_case=with_case) as (_, api):
        (original,) = run_filter(ListSource([email]), api)
        if original.outcome != "agent":
            return
        (again,) = run_filter(ListSource([copy]), api)
    assert again.outcome == "agent"
