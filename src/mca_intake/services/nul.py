"""The NUL character check: PostgreSQL text and JSONB cannot hold U+0000."""


def contains_nul(value: object) -> bool:
    """Whether a string, or any string inside nested dicts, lists and tuples, holds U+0000."""
    if isinstance(value, str):
        return "\x00" in value
    if isinstance(value, dict):
        return any(contains_nul(item) for item in value.values())
    if isinstance(value, list | tuple):
        return any(contains_nul(item) for item in value)
    return False
