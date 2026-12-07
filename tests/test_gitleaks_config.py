"""The database-URL rules of `.gitleaks.toml` report real credentials and spare local ones.

The rules' regexes use syntax shared by Go's RE2 and Python's `re`, so they are checked here
without the gitleaks binary; `make secrets` and the CI job run gitleaks itself. Passwords
here start with `fake-`, so the global placeholder allowlist keeps them out of the real scan;
this test checks only the rules and their own allowlists.
"""

import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import pytest

ROOT = Path(__file__).resolve().parent.parent
RULE_IDS = ("database-url-with-password", "database-url-host-override")


@dataclass(frozen=True)
class Allowlist:
    """One rule-level allowlist: regexes checked against the secret group or the whole match."""

    target: Literal["secret", "match"]
    regexes: tuple[str, ...]


@dataclass(frozen=True)
class Rule:
    """A database-URL rule: its regex and its allowlists."""

    regex: str
    allowlists: tuple[Allowlist, ...]


def _rules() -> tuple[Rule, ...]:
    config = tomllib.loads((ROOT / ".gitleaks.toml").read_text(encoding="utf-8"))
    rules = []
    for raw in config["rules"]:
        if raw["id"] not in RULE_IDS:
            continue
        allowlists = tuple(
            Allowlist(
                target="match" if item["regexTarget"] == "match" else "secret",
                regexes=tuple(str(pattern) for pattern in item["regexes"]),
            )
            for item in raw.get("allowlists", [])
        )
        rules.append(Rule(regex=str(raw["regex"]), allowlists=allowlists))
    return tuple(rules)


def _allowed(rule: Rule, found: re.Match[str]) -> bool:
    for allowlist in rule.allowlists:
        target = found.group(0) if allowlist.target == "match" else found.group(1)
        if any(re.search(pattern, target) for pattern in allowlist.regexes):
            return True
    return False


def _reported(text: str) -> bool:
    """Whether any match of the database-URL rules survives its rule's allowlists."""
    return any(
        not _allowed(rule, found) for rule in _rules() for found in re.finditer(rule.regex, text)
    )


@pytest.mark.parametrize(
    "text",
    [
        "postgresql://app:fake-Xk9p2LmQz7@db.production.internal/app",
        # Split so that the scan of this file does not report the dev password itself.
        "postgresql+psycopg://mca:mca@" + "prod.example.com:5432/x",
        "postgresql://mca:mca@" + "localhost,prod.example.com:5432/db",
        "postgresql://mca:mca@" + "[::1],prod.example.com:5432/db",
        "postgresql://mca:mca@" + "[::1]:5432,[2001:db8::10]:5432/db",
        "postgresql://mca:mca@" + "localhost/db?host=prod.example.com",
        "postgresql://mca:mca@" + "localhost:5432/db?sslmode=require&hostaddr=203.0.113.5",
        "postgresql://${POSTGRES_USER:-mca}:mca@" + "localhost/db?host=prod.example.com",
        "postgresql://mca:mca@" + "localhost/app?application_name=x(1)&host=prod.example.com",
        "postgresql://mca:mca@" + "localhost/app?application_name=a;b&host=prod.example.com",
        "postgresql://mca:mca@" + "localhost/app?%68ost=prod.example.com",
        "postgresql://mca:mca@" + "localhost/app?application_name=[x]&host=prod.example.com",
        "postgresql://mca:mca@" + "localhost/app(1)?host=prod.example.com",
        "postgresql://mca:mca@" + "localhost/app?sslmode=disable&%68%6Fst%61ddr=203.0.113.5",
        "redis://:fake-N7qV2xL9sK4pT8wD@cache.prod.example:6379/0",
        "rediss://:fake-N7qV2xL9sK4pT8wD@cache.prod.example:6380/0",
        "postgresql://user:fake-Xk9p2LmQz7@[2001:db8::10]/app",
        "[x](redis://:fake-N7qV2xL9sK4pT8wD@cache.prod.example:6379/0).",
        "postgresql://app:fake-Xk9p2LmQz7@prod.example/db?application_name="
        + "postgresql://mca:mca@"
        + "localhost",
        "postgresql://user:${POSTGRES_PASSWORD}@localhost/db?application_name="
        + "postgresql://app:fake-Xk9p2LmQz7@prod.example/db",
        "postgresql://user:${POSTGRES_PASSWORD}@localhost/db?options="
        + "postgresql://app:fake-Xk9p2LmQz7@prod.example/db?host=prod.example",
    ],
)
def test_real_or_remote_credentials_are_reported(text: str) -> None:
    assert _reported(text)


@pytest.mark.parametrize(
    "text",
    [
        "postgresql+psycopg://mca:mca@localhost:5432/mca_intake",
        "postgresql+psycopg://${POSTGRES_USER:-mca}:${POSTGRES_PASSWORD:-mca}@db:5432/x",
        "postgresql://user:secret@db failed",
        "postgresql+psycopg://user:pass@host:5432/db",
        "postgresql://mca:mca@[::1]/app",
        "postgresql+psycopg://mca:mca@localhost:5432/mca_intake?sslmode=disable",
        "See [Redis](redis://:mca@localhost).",
        "see redis://:mca@localhost, then",
        "[db](postgresql://mca:mca@" + "localhost/app) and [docs](https://example.com/c?host=x)",
        "postgresql://user:${POSTGRES_PASSWORD}@localhost/db?host=prod.example.com",
    ],
)
def test_local_development_urls_are_not_reported(text: str) -> None:
    assert not _reported(text)
