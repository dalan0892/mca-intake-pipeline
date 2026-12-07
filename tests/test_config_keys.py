"""Unit tests of the API key settings: length, distinct keys, empty means unset."""

import pytest
from pydantic import SecretStr, ValidationError

from mca_intake.config import API_KEY_MAX_LENGTH, API_KEY_MIN_LENGTH, Settings

GOOD = "k" * API_KEY_MIN_LENGTH


def settings(**keys: object) -> Settings:
    """Settings with the given values and nothing read from `.env`."""
    return Settings(_env_file=None, **keys)  # type: ignore[call-arg]  # pydantic-settings init arg


def test_keys_are_unset_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("API_KEY_FILTER", "API_KEY_AGENT", "API_KEY_HUMAN"):
        monkeypatch.delenv(name, raising=False)
    config = settings()
    assert (config.api_key_filter, config.api_key_agent, config.api_key_human) == (None,) * 3


def test_keys_come_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("API_KEY_AGENT", GOOD)
    monkeypatch.setenv("API_KEY_HUMAN", "")
    config = settings()
    assert config.api_key_agent == SecretStr(GOOD)
    assert config.api_key_human is None


@pytest.mark.parametrize("empty", ["", SecretStr("")])
def test_an_empty_key_is_unset(empty: object) -> None:
    assert settings(api_key_filter=empty).api_key_filter is None


def test_a_short_key_is_an_error_that_does_not_show_it() -> None:
    short = "s" * (API_KEY_MIN_LENGTH - 1)
    with pytest.raises(ValidationError) as error:
        settings(api_key_human=short)
    assert short not in str(error.value)
    assert f"at least {API_KEY_MIN_LENGTH} characters" in str(error.value)


def test_two_roles_with_one_key_is_an_error_that_does_not_show_it() -> None:
    with pytest.raises(ValidationError) as error:
        settings(api_key_filter=GOOD, api_key_human=GOOD)
    assert GOOD not in str(error.value)
    assert "same API key" in str(error.value)


def test_distinct_keys_are_accepted() -> None:
    config = settings(api_key_filter=GOOD, api_key_agent=GOOD + "a", api_key_human=GOOD + "h")
    assert config.api_key_human == SecretStr(GOOD + "h")


def test_a_key_that_fits_the_header_limit_is_accepted() -> None:
    key = "k" * API_KEY_MAX_LENGTH
    assert settings(api_key_human=key).api_key_human == SecretStr(key)


def test_a_key_too_long_for_the_header_limit_is_refused() -> None:
    with pytest.raises(ValidationError, match="at most 993 characters"):
        settings(api_key_human="k" * (API_KEY_MAX_LENGTH + 1))


@pytest.mark.parametrize("key", [" " + GOOD, GOOD + "\n", GOOD[:16] + " " + GOOD[16:]])
def test_a_key_with_whitespace_is_refused(key: str) -> None:
    with pytest.raises(ValidationError, match="no whitespace"):
        settings(api_key_agent=key)
