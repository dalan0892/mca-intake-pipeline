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

    @property
    def size(self) -> int:
        """Content size in bytes."""
        return len(self.content)


@dataclass(frozen=True, slots=True)
class InboundItem:
    """One inbound event, normalized by a source adapter.

    `(source, external_id)` is unique: a Gmail message id, a form submission id, a file
    content hash. `thread_key` links follow-ups to a case (email thread, form session id).
    `sender`, `subject`, `body` and `headers` are untrusted data.

    Email sources also fill `message_id`, `in_reply_to` and `references` (each id as
    `<...>`, the format of `outbox.message_id_header`), `subject`, `headers` (all
    top-level headers in order, for the noise filter) and `part_types` (the lowercase MIME
    type of every part, depth first, the email itself first, for the noise filter). Other
    sources leave them empty.
    """

    source: str
    external_id: str
    sender: str
    received_at: datetime
    body: str = ""
    thread_key: str | None = None
    attachments: tuple[Attachment, ...] = ()
    message_id: str | None = None
    in_reply_to: str | None = None
    references: tuple[str, ...] = ()
    subject: str = ""
    headers: tuple[tuple[str, str], ...] = ()
    part_types: tuple[str, ...] = ()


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
