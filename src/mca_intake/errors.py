"""Project exceptions: everything the intake code raises on purpose derives from IntakeError."""


class IntakeError(Exception):
    """Base of the project's own exceptions."""


class ExternalIdConflictError(IntakeError):
    """The source key of an email is already used by an email with another Message-ID."""


class NotFoundError(IntakeError):
    """A record a request names does not exist; the message says which kind."""


class ConflictError(IntakeError):
    """A request contradicts what is already stored; the message says what."""


class ValidationFailed(IntakeError):  # noqa: N818 - the project's error names say what failed
    """Input breaks a rule of the intake; the message says which rule."""


class TransientError(IntakeError):
    """A failure that may pass: the network, a timeout, a busy or failing server; retry later."""


class PermanentError(IntakeError):
    """A refusal that repeats on every retry: this input is never accepted as it is."""


class PayloadTooLarge(PermanentError):  # noqa: N818 - the project's error names say what failed
    """A request body is larger than the API accepts; the message gives the limit."""


class StorageUnavailable(TransientError):  # noqa: N818 - the project's error names say what failed
    """The file storage could not be read or written (disk full, I/O error); retry later."""
