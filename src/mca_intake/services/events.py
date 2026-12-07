"""The one place that writes events: the type follows from the payload's class.

A payload model shared by several event types (`DecisionPayload`: `case_linked` and
`noise_received`) needs the type named; a type that does not fit the payload is a programming
error and nothing is written.
"""

import uuid
from collections.abc import Mapping
from types import MappingProxyType
from typing import Final, get_args

from pydantic import BaseModel, RootModel
from sqlalchemy.orm import Session

from mca_intake.db.models import Event
from mca_intake.domain import EVENT_PAYLOADS, EventType


def _payload_classes(model: type[BaseModel]) -> tuple[type[BaseModel], ...]:
    """The model itself and, for a root model over a union, each model of the union."""
    if not issubclass(model, RootModel):
        return (model,)
    members = get_args(model.model_fields["root"].annotation)
    return (model, *(m for m in members if isinstance(m, type) and issubclass(m, BaseModel)))


def _event_types_by_class() -> dict[type[BaseModel], frozenset[EventType]]:
    found: dict[type[BaseModel], set[EventType]] = {}
    for event_type, model in EVENT_PAYLOADS.items():
        for payload_class in _payload_classes(model):
            found.setdefault(payload_class, set()).add(event_type)
    return {payload_class: frozenset(types) for payload_class, types in found.items()}


EVENT_TYPES_BY_PAYLOAD: Final[Mapping[type[BaseModel], frozenset[EventType]]] = MappingProxyType(
    _event_types_by_class()
)
"""The event types each payload class can be written as (the reverse of `EVENT_PAYLOADS`)."""


def event_type_for(payload: BaseModel, event_type: EventType | None = None) -> EventType:
    """The event type `payload` is written as.

    Raises:
        ValueError: the payload class belongs to no event type, it is shared and `event_type`
            is missing, or `event_type` does not take this payload class.
    """
    payload_class = type(payload)
    types = EVENT_TYPES_BY_PAYLOAD.get(payload_class)
    if types is None:
        raise ValueError(f"{payload_class.__name__} is not an event payload")
    if event_type is None:
        if len(types) != 1:
            raise ValueError(f"{payload_class.__name__} is shared, so event_type is required")
        (only,) = types
        return only
    if event_type not in types:
        raise ValueError(f"{event_type} does not take a {payload_class.__name__}")
    return event_type


def record_event(
    session: Session,
    case_id: uuid.UUID | None,
    payload: BaseModel,
    *,
    event_type: EventType | None = None,
) -> None:
    """Add one event for `case_id` (or no case); the caller commits.

    Raises:
        ValueError: the payload does not fit the event type (see `event_type_for`); nothing
            is added then.
    """
    resolved = event_type_for(payload, event_type)
    session.add(
        Event(case_id=case_id, type=resolved.value, payload=payload.model_dump(mode="json"))
    )
