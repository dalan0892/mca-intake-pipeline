"""Source and service adapters: the `Source` interface and the sources that implement it."""

from mca_intake.adapters.base import Attachment, InboundItem, Source
from mca_intake.adapters.folder import FolderSource, MalformedEmailError

__all__ = ["Attachment", "FolderSource", "InboundItem", "MalformedEmailError", "Source"]
