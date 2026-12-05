"""The source interface: the only thing the core knows about where applications come from.

Each source (Gmail, web form, Drive upload, webhook, local folder) is an adapter that turns
its native events into `InboundItem`s. Nothing outside an adapter may depend on a specific
source.
"""

import hashlib
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol, runtime_checkable


@dataclass(frozen=True, slots=True)
class Attachment:
    """A file that came with an inbound item."""

    filename: str
    content_type: str
    content: bytes = field(repr=False)

    @property
    def sha256(self) -> str:
        """Content hash: attachments are deduplicated by it across all sources."""
        return hashlib.sha256(self.content).hexdigest()


@dataclass(frozen=True, slots=True)
class InboundItem:
    """One inbound event, normalized by a source adapter.

    `(source, external_id)` is unique: a Gmail message id, a form submission id, a file
    content hash. `thread_key` links follow-ups to a case (email thread, form session id).
    `sender` and `body` are untrusted data.
    """

    source: str
    external_id: str
    sender: str
    received_at: datetime
    body: str = ""
    thread_key: str | None = None
    attachments: tuple[Attachment, ...] = ()


@runtime_checkable
class Source(Protocol):
    """A source of inbound items."""

    @property
    def name(self) -> str:
        """Stable source name stored in `inbound_items.source`, e.g. `gmail`."""
        ...

    def fetch_new(self) -> Iterable[InboundItem]:
        """Return items that have not been fetched before; duplicates are dropped downstream."""
        ...
