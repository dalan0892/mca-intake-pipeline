"""Source and service adapters. Stage 1 defines only the `Source` interface."""

from mca_intake.adapters.base import Attachment, InboundItem, Source

__all__ = ["Attachment", "InboundItem", "Source"]
