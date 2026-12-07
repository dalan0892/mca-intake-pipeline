"""The dictionary of domain types: the words statuses, decisions and events are spelled with.

Every vocabulary is a `StrEnum`, so a member is the same string the API, JSON and the database
see. Each event type has a payload model; an event payload is built through its model, and
`events.type` accepts only `EventType` values. This module imports nothing from the package.
"""

import uuid
from collections.abc import Mapping
from enum import StrEnum
from types import MappingProxyType
from typing import Final

from pydantic import BaseModel, ConfigDict, RootModel


class CaseStatus(StrEnum):
    """Status of a case."""

    NEW = "new"
    IN_PROGRESS = "in_progress"
    COMPLETE = "complete"
    AWAITING_CLIENT = "awaiting_client"
    NEEDS_REVIEW = "needs_review"
    CLOSED = "closed"


CLOSED_CASE_STATUSES: Final = frozenset({CaseStatus.COMPLETE, CaseStatus.CLOSED})
"""Nothing more is added to a case in these statuses; a reply to one starts a new case."""


class DecisionKind(StrEnum):
    """What was decided about an inbound email."""

    LINK = "link"
    NEW_CASE = "new_case"
    NOISE = "noise"
    FLAG = "flag"


class Role(StrEnum):
    """Who decided or raised a flag."""

    FILTER = "filter"
    AGENT = "agent"
    HUMAN = "human"


class FlagSeverity(StrEnum):
    """How much a flag blocks: `hard` blocks anything going out, `soft` follow-up requests."""

    SOFT = "soft"
    HARD = "hard"


class Classification(StrEnum):
    """What an inbound email turned out to be."""

    NEW_APPLICATION = "new_application"
    REPLY = "reply"
    NOISE = "noise"


class OutboxStatus(StrEnum):
    """Status of an outgoing message."""

    DRAFT = "draft"
    APPROVED = "approved"
    SENT = "sent"
    FAILED = "failed"
    CANCELLED = "cancelled"


class EventType(StrEnum):
    """Type of an event in the audit log."""

    INBOUND_RECEIVED = "inbound_received"
    CASE_CREATED = "case_created"
    CASE_LINKED = "case_linked"
    NOISE_RECEIVED = "noise_received"
    FLAG_RAISED = "flag_raised"


CONFIDENCE_THRESHOLD: Final = 0.8
"""Below this confidence an agent's link or new case is not accepted."""


class _Payload(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class InboundReceivedPayload(_Payload):
    """Payload of `inbound_received`: an email was stored."""

    inbound_item_id: uuid.UUID
    source: str


class DecisionPayload(_Payload):
    """Payload of `case_linked` and `noise_received`: a decision about an email."""

    inbound_item_id: uuid.UUID
    decision: DecisionKind
    decided_by: Role
    confidence: float | None
    reason: str


class CaseCreatedPayload(DecisionPayload):
    """Payload of `case_created`: a `new_case` decision and the case it continues, if any."""

    previous_case_id: uuid.UUID | None


class FlagDecisionPayload(DecisionPayload):
    """Payload of `flag_raised` written by a `flag` decision.

    `severity_before` is the severity of the open flag the decision found: `None` when the
    decision created the flag, `soft` when it hardened a soft one, `hard` when it was hard.
    """

    flag_id: uuid.UUID
    kind: str
    severity_before: FlagSeverity | None


class FlagRaisedPayload(_Payload):
    """Payload of `flag_raised` written by `POST /flags`."""

    flag_id: uuid.UUID
    inbound_item_id: uuid.UUID | None
    kind: str
    severity: FlagSeverity
    created_by: Role


class FlagRaisedEventPayload(RootModel[FlagDecisionPayload | FlagRaisedPayload]):
    """Payload of `flag_raised`: from a `flag` decision or from `POST /flags`."""


EVENT_PAYLOADS: Final[Mapping[EventType, type[BaseModel]]] = MappingProxyType(
    {
        EventType.INBOUND_RECEIVED: InboundReceivedPayload,
        EventType.CASE_CREATED: CaseCreatedPayload,
        EventType.CASE_LINKED: DecisionPayload,
        EventType.NOISE_RECEIVED: DecisionPayload,
        EventType.FLAG_RAISED: FlagRaisedEventPayload,
    }
)
"""The payload model of each event type; a payload validates with `model_validate`."""
