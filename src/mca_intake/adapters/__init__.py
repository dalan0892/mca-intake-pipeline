"""Source and service adapters: the `Source` interface, its sources and the intake API client."""

from mca_intake.adapters.base import Attachment, InboundItem, Source
from mca_intake.adapters.folder import FolderSource, MalformedEmailError
from mca_intake.adapters.intake_api import Candidate, IntakeApiClient, IntakeApiError, Stored

__all__ = [
    "Attachment",
    "Candidate",
    "FolderSource",
    "InboundItem",
    "IntakeApiClient",
    "IntakeApiError",
    "MalformedEmailError",
    "Source",
    "Stored",
]
