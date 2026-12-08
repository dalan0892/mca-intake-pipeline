"""The exam's expected outcome of one intake case: the `expected.json` format.

One file per case folder: `tests/fixtures/case_NN/` (case `NN`) and the filter exam's
`tests/fixtures/filter/NN/` (case `filter/NN`). It says what has to be true before the
case runs (`given`), which emails go in (`input`), who decides and what (`decision`, or the code
filter's outcome per file in `filter`), and which rows appear in each of the eight intake tables
(`db`). `tests/test_exam_fixtures.py` checks that every file is valid and agrees with its emails.

Rules of the format:
- Cases are named by letters (`A`, `B`), never by uuid: the runner maps a letter to the id it
  gets from the API. A letter is declared by the case that creates it (`db.cases.added`) or by
  a case in `given.after`.
- `db` lists all eight tables, always (`outbox` too: an empty one means nothing was
  prepared to go out). The number of added rows is compared exactly; a row is
  compared only on the fields it names, and a field named as `null` must be empty.
- A case has a `decision` (the filter or the agent decides its one email), a `filter` list
  (the code filter's outcome for every file of every run, the agent not running), or both.
- `filter` holds one entry per input file per run, in folder order, run 1 first; `runs` (1 or
  2) says how many times the folder goes through the filter. An entry's `outcome` is
  `duplicate`, `noise`, `agent` or `rejected`; `reason` is the exact noise reason
  (`Name: value; ...`) or the quarantine code, and nothing for `agent` and `duplicate`;
  `candidates` are the candidate case letters in rank order (`agent` and `noise` only).
- With `runs: 2`, `db` is the result of both runs together, counted from the state after
  `given`.
- `given.stored` names input files stored through `POST /inbound` (filter key) without a
  decision before the run: the state after a crash between storing and deciding. Their rows
  are part of `given`, not of `db`.
- A file whose outcome is `rejected` in every run need not be an email at all: it is exempt
  from the Message-ID and From checks.
- For the agent, `kind`, `case`, `company` (case and spacing ignored) and
  `confidence >= min_confidence` are checked; its free-text reason is not. A `flag` is the
  agent's "not sure" path, so it needs no `min_confidence`; its `case` is the candidate case.
- Documents come only from emails that land in a case: an email left out of every case
  (a flag, a duplicate) adds no documents.
- A duplicate is caught by the API itself: it writes nothing, so the whole `db` stays empty;
  so does a case whose every filter outcome is `duplicate` or `rejected`.
"""

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from mca_intake.db.models import CASE_STATUSES, FLAG_AUTHORS, FLAG_SEVERITIES, OUTBOX_STATUSES

# The vocabulary below must match the values the API writes.
Classification = Literal["new_application", "reply", "noise"]
EventType = Literal[
    "inbound_received", "case_created", "case_linked", "noise_received", "flag_raised"
]
FilterKind = Literal["duplicate", "noise"]
FilterOutcome = Literal["duplicate", "noise", "agent", "rejected"]
REJECT_REASONS = ("malformed_email", "api_rejected_409", "api_rejected_422")
AgentKind = Literal["link", "new_case", "noise", "flag"]

CaseLetter = Annotated[str, Field(pattern=r"^[A-Z]$")]
CaseId = Annotated[str, Field(pattern=r"^(filter/)?\d{2}$")]
MessageId = Annotated[str, Field(pattern=r"^<[^<>\s]+@[^<>\s]+>$")]
Sha256 = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
FileName = Annotated[str, Field(pattern=r"^[^/\\]+$")]
ContentType = Annotated[str, Field(pattern=r"^[a-z0-9.+-]+/[a-z0-9.+-]+$")]


class Strict(BaseModel):
    """Base of every part of the format: frozen, and an unknown field is an error."""

    model_config = ConfigDict(extra="forbid", frozen=True)


def _check_in(value: str | None, allowed: tuple[str, ...], what: str) -> None:
    if value is not None and value not in allowed:
        raise ValueError(f"{what} {value!r} is not one of {allowed}")


class OutboxSeed(Strict):
    """An email of ours that is already in `outbox` before the case runs."""

    file: str = Field(pattern=r"^_shared/[^/\\]+\.eml$")
    case: CaseLetter
    status: str
    message_id_header: MessageId

    @model_validator(mode="after")
    def _known_status(self) -> "OutboxSeed":
        _check_in(self.status, OUTBOX_STATUSES, "outbox status")
        return self


class Given(Strict):
    """What must be true before the case runs."""

    after: list[CaseId] = []
    outbox: list[OutboxSeed] = []
    stored: list[FileName] = []
    case_status: dict[CaseLetter, str] = {}

    @model_validator(mode="after")
    def _known_statuses(self) -> "Given":
        for status in self.case_status.values():
            _check_in(status, CASE_STATUSES, "case status")
        return self


class Decision(Strict):
    """Who decides about the input and what: the code filter or the agent."""

    by: Literal["filter", "agent"]
    kind: FilterKind | AgentKind
    case: CaseLetter | None = None
    company: str | None = None
    min_confidence: float | None = Field(default=None, ge=0, le=1)

    @model_validator(mode="after")
    def _consistent(self) -> "Decision":
        if self.by == "filter":
            _check_in(self.kind, ("duplicate", "noise"), "filter decision")
            if self.min_confidence is not None or self.company is not None:
                raise ValueError("the filter has no confidence and names no company")
            return self
        _check_in(self.kind, ("link", "new_case", "noise", "flag"), "agent decision")
        if self.kind != "flag" and self.min_confidence is None:
            raise ValueError(f"agent decision {self.kind!r} needs min_confidence")
        if self.kind in {"link", "new_case"} and (self.case is None or self.company is None):
            raise ValueError(f"{self.kind!r} needs a case and a company")
        return self


class FilterResult(Strict):
    """The code filter's outcome for one input file in one run."""

    run: int = Field(ge=1, le=2)
    file: FileName
    outcome: FilterOutcome
    reason: str | None = Field(default=None, min_length=1)
    candidates: list[CaseLetter] = []

    @model_validator(mode="after")
    def _consistent(self) -> "FilterResult":
        if self.outcome in {"noise", "rejected"} and self.reason is None:
            raise ValueError(f"outcome {self.outcome!r} needs a reason")
        if self.outcome in {"agent", "duplicate"} and self.reason is not None:
            raise ValueError(f"outcome {self.outcome!r} has no reason")
        if self.outcome == "rejected":
            _check_in(self.reason, REJECT_REASONS, "quarantine reason")
        if self.outcome in {"duplicate", "rejected"} and self.candidates:
            raise ValueError(f"outcome {self.outcome!r} has no candidates")
        if len(set(self.candidates)) != len(self.candidates):
            raise ValueError("a candidate case is listed twice")
        return self


class InboundItemRow(Strict):
    """A row expected in `inbound_items`; `references` counts Message-IDs in References.

    `subject_length` is the length of the stored subject, after any cut to the contract's limit.
    """

    message_id_header: MessageId
    case: CaseLetter | None = None
    classification: Classification | None = None
    references: int | None = Field(default=None, ge=0)
    sender: str | None = None
    subject_length: int | None = Field(default=None, ge=0)


class AttachmentRow(Strict):
    """A row expected in `inbound_attachments`: one attachment of a stored email."""

    message_id_header: MessageId
    position: int = Field(ge=0)
    filename: FileName
    content_type: ContentType
    sha256: Sha256


class CaseRow(Strict):
    """A new row expected in `cases`."""

    case: CaseLetter
    sender: str | None = None
    company_name: str | None = None
    status: str | None = None

    @model_validator(mode="after")
    def _known_status(self) -> "CaseRow":
        _check_in(self.status, CASE_STATUSES, "case status")
        return self


class CaseChange(Strict):
    """A case from an earlier step whose status must end up as given."""

    case: CaseLetter
    status: str

    @model_validator(mode="after")
    def _known_status(self) -> "CaseChange":
        _check_in(self.status, CASE_STATUSES, "case status")
        return self


class CaseThreadRow(Strict):
    """A new row expected in `case_threads`."""

    case: CaseLetter
    thread_key: str = Field(min_length=1)


class DocumentRow(Strict):
    """A new row expected in `documents`."""

    case: CaseLetter
    filename: FileName
    sha256: Sha256


class FlagRow(Strict):
    """A new row expected in `case_flags`; `message_id_header` names the email it is about."""

    case: CaseLetter | None = None
    message_id_header: MessageId | None = None
    kind: str = Field(min_length=1)
    severity: str
    created_by: str

    @model_validator(mode="after")
    def _known_values(self) -> "FlagRow":
        _check_in(self.severity, FLAG_SEVERITIES, "flag severity")
        _check_in(self.created_by, FLAG_AUTHORS, "flag author")
        return self


class EventRow(Strict):
    """A new row expected in `events`."""

    type: EventType
    case: CaseLetter | None = None


class InboundItems(Strict):
    """Rows added to `inbound_items`."""

    added: list[InboundItemRow]


class InboundAttachments(Strict):
    """Rows added to `inbound_attachments`."""

    added: list[AttachmentRow]


class Cases(Strict):
    """Rows added to `cases` and status changes of earlier cases."""

    added: list[CaseRow]
    changed: list[CaseChange]


class CaseThreads(Strict):
    """Rows added to `case_threads`."""

    added: list[CaseThreadRow]


class Documents(Strict):
    """Rows added to `documents`."""

    added: list[DocumentRow]


class CaseFlags(Strict):
    """Rows added to `case_flags`."""

    added: list[FlagRow]


class Events(Strict):
    """Rows added to `events`."""

    added: list[EventRow]


class OutboxRow(Strict):
    """A new row expected in `outbox`: an email of ours prepared for a case."""

    case: CaseLetter
    status: str

    @model_validator(mode="after")
    def _known_status(self) -> "OutboxRow":
        _check_in(self.status, OUTBOX_STATUSES, "outbox status")
        return self


class Outbox(Strict):
    """Rows added to `outbox`; empty means nothing was prepared to go out."""

    added: list[OutboxRow]


class Db(Strict):
    """Expected changes in all eight intake tables; none may be left out."""

    inbound_items: InboundItems
    inbound_attachments: InboundAttachments
    cases: Cases
    case_threads: CaseThreads
    documents: Documents
    case_flags: CaseFlags
    events: Events
    outbox: Outbox

    def changes(self) -> int:
        """How many rows are added or changed across all eight tables."""
        return (
            len(self.inbound_items.added)
            + len(self.inbound_attachments.added)
            + len(self.cases.added)
            + len(self.cases.changed)
            + len(self.case_threads.added)
            + len(self.documents.added)
            + len(self.case_flags.added)
            + len(self.events.added)
            + len(self.outbox.added)
        )

    def letters(self) -> set[str]:
        """Every case letter the expected rows mention."""
        found = {r.case for r in self.inbound_items.added}
        found |= {r.case for r in self.cases.added} | {r.case for r in self.cases.changed}
        found |= {r.case for r in self.case_threads.added} | {r.case for r in self.documents.added}
        found |= {r.case for r in self.case_flags.added} | {r.case for r in self.events.added}
        found |= {r.case for r in self.outbox.added}
        return {letter for letter in found if letter is not None}


class Expected(Strict):
    """The whole `expected.json` of one case."""

    case: CaseId
    title: str = Field(min_length=1)
    spec: str = Field(min_length=1)
    given: Given = Given()
    input: list[FileName] = Field(min_length=1)
    decision: Decision | None = None
    filter: list[FilterResult] = []
    runs: int = Field(default=1, ge=1, le=2)
    db: Db
    traps: list[str] = []

    @model_validator(mode="after")
    def _someone_decides(self) -> "Expected":
        if self.decision is None and not self.filter:
            raise ValueError("a case needs a decision or the filter's outcomes")
        if self.runs > 1 and not self.filter:
            raise ValueError("a second run needs the filter's outcomes")
        return self

    @model_validator(mode="after")
    def _every_file_every_run(self) -> "Expected":
        if not self.filter:
            return self
        expected = [(run, name) for run in range(1, self.runs + 1) for name in self.input]
        if [(r.run, r.file) for r in self.filter] != expected:
            raise ValueError("filter needs one entry per input file per run, in input order")
        return self

    @model_validator(mode="after")
    def _stored_are_inputs(self) -> "Expected":
        if not set(self.given.stored) <= set(self.input):
            raise ValueError("given.stored names a file that is not an input")
        return self

    @model_validator(mode="after")
    def _not_after_itself(self) -> "Expected":
        if self.case in self.given.after:
            raise ValueError("a case cannot run after itself")
        return self

    @model_validator(mode="after")
    def _duplicate_writes_nothing(self) -> "Expected":
        silent = {"duplicate", "rejected"}
        by_decision = self.decision is not None and self.decision.kind == "duplicate"
        by_filter = bool(self.filter) and all(r.outcome in silent for r in self.filter)
        if (by_decision or by_filter) and self.db.changes():
            raise ValueError("a duplicate writes nothing: every table in db must stay empty")
        return self

    def rejected_files(self) -> set[str]:
        """Input files the filter rejects in every run: they need not be emails."""
        if not self.filter:
            return set()
        kept = {r.file for r in self.filter if r.outcome != "rejected"}
        return set(self.input) - kept

    def created(self) -> set[str]:
        """Case letters this case creates."""
        return {row.case for row in self.db.cases.added}

    def given_letters(self) -> set[str]:
        """Case letters the preconditions need before the case runs."""
        return set(self.given.case_status) | {seed.case for seed in self.given.outbox}

    def used(self) -> set[str]:
        """Case letters this case refers to anywhere."""
        used = self.db.letters() | self.given_letters()
        if self.decision is not None and self.decision.case is not None:
            used.add(self.decision.case)
        for result in self.filter:
            used |= set(result.candidates)
        return used


def load_expected(path: Path) -> Expected:
    """Read and validate one `expected.json`."""
    return Expected.model_validate(json.loads(path.read_text(encoding="utf-8")))


def run_order(catalogue: Mapping[str, Expected], case: str) -> list[str]:
    """Cases to run before `case`, dependencies first, each once.

    Raises:
        KeyError: `given.after` names a case that is not in the catalogue.
        ValueError: the `given.after` chain has a cycle.
    """
    order: list[str] = []
    visiting: set[str] = set()

    def visit(name: str) -> None:
        if name in order:
            return
        if name in visiting:
            raise ValueError(f"cycle in given.after through case {name}")
        visiting.add(name)
        for dep in catalogue[name].given.after:
            visit(dep)
        visiting.discard(name)
        order.append(name)

    visit(case)
    return order[:-1]


def letters_before(catalogue: Mapping[str, Expected], case: str) -> set[str]:
    """Letters created by the cases that run before `case`: what its `given` may use."""
    known: set[str] = set()
    for dep in run_order(catalogue, case):
        known |= catalogue[dep].created()
    return known


def known_letters(catalogue: Mapping[str, Expected], case: str) -> set[str]:
    """Letters a case may use: created by itself or by a case that runs before it."""
    return letters_before(catalogue, case) | catalogue[case].created()
