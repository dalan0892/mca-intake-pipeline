"""The Source interface and InboundItem."""

import hashlib
from collections.abc import Iterable
from datetime import UTC, datetime

from mca_intake.adapters import Attachment, InboundItem, Source


class FakeSource:
    name = "fake"

    def fetch_new(self) -> Iterable[InboundItem]:
        yield InboundItem(
            source=self.name,
            external_id="1",
            sender="broker@example.com",
            received_at=datetime(2026, 12, 5, tzinfo=UTC),
            attachments=(Attachment("a.pdf", "application/pdf", b"%PDF-1.7"),),
        )


def test_attachment_hash_is_content_based() -> None:
    a = Attachment("a.pdf", "application/pdf", b"same")
    b = Attachment("other-name.pdf", "application/pdf", b"same")
    assert a.sha256 == b.sha256 == hashlib.sha256(b"same").hexdigest()


def test_attachment_repr_hides_content() -> None:
    assert "secret-bytes" not in repr(Attachment("a.pdf", "application/pdf", b"secret-bytes"))


def test_fake_source_satisfies_protocol() -> None:
    source = FakeSource()
    assert isinstance(source, Source)
    items = list(source.fetch_new())
    assert items[0].thread_key is None
    assert items[0].attachments[0].filename == "a.pdf"


def test_attachment_size_is_content_length() -> None:
    assert Attachment("a.pdf", "application/pdf", b"12345").size == 5


def test_inbound_item_email_fields_default_to_empty() -> None:
    item = InboundItem(
        source="fake", external_id="1", sender="", received_at=datetime(2026, 12, 5, tzinfo=UTC)
    )
    assert (item.message_id, item.in_reply_to, item.references, item.subject, item.headers) == (
        None,
        None,
        (),
        "",
        (),
    )
