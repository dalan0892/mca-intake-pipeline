"""Project exceptions: everything the intake code raises on purpose derives from IntakeError."""


class IntakeError(Exception):
    """Base of the project's own exceptions."""


class ExternalIdConflictError(IntakeError):
    """The source key of an email is already used by an email with another Message-ID."""
