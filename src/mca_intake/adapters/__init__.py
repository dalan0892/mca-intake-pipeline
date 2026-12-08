"""Source and service adapters: the `Source` interface, its sources and the intake API client."""

from mca_intake.adapters.base import Attachment, InboundItem, Source, SourceReject
from mca_intake.adapters.folder import FolderSource, MalformedEmailError
from mca_intake.adapters.intake_api import (
    ApiRejected,
    ApiUnavailable,
    Candidate,
    IntakeApiClient,
    IntakeApiError,
    Stored,
    StoredEmail,
    intake_api_client,
)

__all__ = [
    "ApiRejected",
    "ApiUnavailable",
    "Attachment",
    "Candidate",
    "FolderSource",
    "InboundItem",
    "IntakeApiClient",
    "IntakeApiError",
    "MalformedEmailError",
    "Source",
    "SourceReject",
    "Stored",
    "StoredEmail",
    "intake_api_client",
]
