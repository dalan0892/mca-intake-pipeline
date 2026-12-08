"""Acceptance tests: storing emails and files on disk, named by their sha256.

Each test names the rule of the step's contract it checks (rule7-rule13) in its name; the
checklist items of the step are named `test_checklist_...`.

The blob routes run on the real app with settings that name the test's own blob directory
(`blob_dir`, under `tmp_path`); they need no database. `run_filter` runs against the real API
on the test database through `IntakeApiClient(TestClient(app))` with the filter's key (`db`
tests), or against a fake API behind `httpx.MockTransport` (no database). Failures the real API
cannot give on demand (5xx, 429, 422 on an upload) come from the fake API or from a mock in
front of the real one.
"""

import hashlib
import json
import logging
import os
import re
import threading
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, fields, replace
from datetime import UTC, datetime
from email.message import EmailMessage
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from factories import API_KEYS, FIXTURES, ListSource, bearer, blob_settings, seed_email
from factories import email as inbound_body
from mca_intake.adapters.base import Attachment, InboundItem
from mca_intake.adapters.folder import FolderSource, parse_eml
from mca_intake.adapters.intake_api import (
    ApiRejected,
    ApiUnavailable,
    IntakeApiClient,
    IntakeApiError,
    StoredEmail,
    inbound_payload,
)
from mca_intake.api.app import create_app
from mca_intake.api.inbound import InboundIn
from mca_intake.config import Settings, get_settings
from mca_intake.core.filter import run_filter, same_email
from mca_intake.db.models import Event, InboundAttachment, InboundItemRecord
from mca_intake.domain import Role
from mca_intake.errors import PermanentError

T0 = datetime(2026, 12, 1, 15, 0, tzinfo=UTC)
OCTET = {"Content-Type": "application/octet-stream"}
MIB = 1024 * 1024
SECRET = "SECRET-CONTENT-MARKER-7f3a"
"""A text that appears only inside file and email content, never in an id."""
FILE = f"%PDF-1.7 bank statement {SECRET} balance 1,234.56".encode()


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def blob_path(root: Path, sha: str) -> Path:
    """Where the contract stores a file: `ab/cd/<sha256>` under the blob directory."""
    return root / sha[:2] / sha[2:4] / sha


def files_in(root: Path) -> list[Path]:
    """Every file under `root`, temporary files included."""
    return sorted(p for p in root.rglob("*") if p.is_file()) if root.exists() else []


def snapshot(root: Path) -> dict[Path, tuple[int, int, bytes]]:
    """Each file's inode, modification time and bytes: a rewrite changes at least one."""
    return {p: (p.stat().st_ino, p.stat().st_mtime_ns, p.read_bytes()) for p in files_in(root)}


# --- the blob routes on the real app, without a database ------------------------------------


@pytest.fixture
def blob_app(blob_dir: Path) -> Iterator[FastAPI]:
    """The app with the known role keys, storing files in the test's `blob_dir`."""
    app = create_app()
    settings = blob_settings(blob_dir)
    app.dependency_overrides[get_settings] = lambda: settings
    yield app
    app.dependency_overrides.clear()


def use_settings(app: FastAPI, settings: Settings) -> None:
    app.dependency_overrides[get_settings] = lambda: settings


def as_role(app: FastAPI, role: Role | None) -> TestClient:
    headers = bearer(role) if role is not None else {}
    return TestClient(app, headers=headers, raise_server_exceptions=False)


def put(app: FastAPI, sha: str, data: bytes, role: Role | None = Role.FILTER) -> httpx.Response:
    response: httpx.Response = as_role(app, role).put(f"/blobs/{sha}", content=data, headers=OCTET)
    return response


def get(app: FastAPI, sha: str, role: Role | None) -> httpx.Response:
    response: httpx.Response = as_role(app, role).get(f"/blobs/{sha}")
    return response


# --- rule 7: PUT /blobs/{sha256} ------------------------------------------------------------


def test_rule7_new_file_is_201_and_stored_under_ab_cd_sha256(
    blob_app: FastAPI, blob_dir: Path
) -> None:
    sha = sha256(FILE)

    response = put(blob_app, sha, FILE)

    assert response.status_code == 201, response.text
    assert blob_path(blob_dir, sha).read_bytes() == FILE
    assert files_in(blob_dir) == [blob_path(blob_dir, sha)]


def test_rule7_two_different_files_are_two_files_each_under_its_own_hash(
    blob_app: FastAPI, blob_dir: Path
) -> None:
    other = b"another file"

    assert put(blob_app, sha256(FILE), FILE).status_code == 201
    assert put(blob_app, sha256(other), other).status_code == 201

    assert files_in(blob_dir) == sorted(
        [blob_path(blob_dir, sha256(FILE)), blob_path(blob_dir, sha256(other))]
    )
    assert blob_path(blob_dir, sha256(other)).read_bytes() == other


def test_rule7_repeat_upload_is_200_and_writes_nothing(blob_app: FastAPI, blob_dir: Path) -> None:
    sha = sha256(FILE)
    assert put(blob_app, sha, FILE).status_code == 201
    stored = blob_path(blob_dir, sha)
    os.utime(stored, (1_000_000_000, 1_000_000_000))
    before = snapshot(blob_dir)

    again = put(blob_app, sha, FILE)

    assert again.status_code == 200, again.text
    assert snapshot(blob_dir) == before


def test_rule7_sha256_of_other_bytes_in_the_path_is_422_and_writes_nothing(
    blob_app: FastAPI, blob_dir: Path
) -> None:
    wrong = sha256(b"not these bytes")

    response = put(blob_app, wrong, FILE)

    assert response.status_code == 422, response.text
    assert files_in(blob_dir) == []


def test_rule7_mismatch_never_replaces_a_stored_file(blob_app: FastAPI, blob_dir: Path) -> None:
    sha = sha256(FILE)
    assert put(blob_app, sha, FILE).status_code == 201
    before = snapshot(blob_dir)

    response = put(blob_app, sha, b"forged bytes under a stored hash")

    assert response.status_code == 422, response.text
    assert snapshot(blob_dir) == before


BAD_PATHS = {
    "uppercase": sha256(FILE).upper(),
    "one_uppercase_letter": "A" + sha256(FILE)[1:],
    "63_chars": sha256(FILE)[:63],
    "65_chars": sha256(FILE) + "0",
    "not_hex": "g" * 64,
    "dots": "." * 64,
    "empty_like": "0",
    "sha256_prefix": "sha256:" + sha256(FILE)[:57],
}


@pytest.mark.parametrize("path", BAD_PATHS.values(), ids=BAD_PATHS.keys())
def test_rule7_path_that_is_not_64_lowercase_hex_is_422_and_writes_nothing(
    blob_app: FastAPI, blob_dir: Path, path: str
) -> None:
    response = put(blob_app, path, FILE)

    assert response.status_code == 422, response.text
    assert files_in(blob_dir) == []


def test_rule7_default_limit_is_25_mib(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("BLOB_MAX_BYTES", raising=False)

    assert Settings(_env_file=None).blob_max_bytes == 25 * MIB


def test_rule7_blob_dir_comes_from_the_blob_dir_variable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("BLOB_DIR", str(tmp_path / "from-env"))

    assert Settings(_env_file=None).blob_dir == tmp_path / "from-env"


def test_rule7_file_over_25_mib_is_413_and_writes_nothing(
    blob_app: FastAPI, blob_dir: Path
) -> None:
    data = b"\x00" * (25 * MIB + 1)

    response = put(blob_app, sha256(data), data)

    assert response.status_code == 413, response.text[:200]
    assert files_in(blob_dir) == []


def test_rule7_file_over_the_configured_limit_is_413_and_one_at_the_limit_is_stored(
    blob_app: FastAPI, blob_dir: Path
) -> None:
    use_settings(blob_app, blob_settings(blob_dir, blob_max_bytes=16))
    at_limit, over = b"x" * 16, b"y" * 17

    assert put(blob_app, sha256(over), over).status_code == 413
    assert files_in(blob_dir) == []
    assert put(blob_app, sha256(at_limit), at_limit).status_code == 201
    assert files_in(blob_dir) == [blob_path(blob_dir, sha256(at_limit))]


def test_rule7_too_large_wins_over_a_wrong_hash_but_never_writes(
    blob_app: FastAPI, blob_dir: Path
) -> None:
    use_settings(blob_app, blob_settings(blob_dir, blob_max_bytes=16))

    response = put(blob_app, sha256(b"other"), b"z" * 64)

    assert response.status_code in {413, 422}
    assert files_in(blob_dir) == []


@pytest.mark.parametrize("role", [Role.AGENT, Role.HUMAN])
def test_rule7_agent_and_human_may_not_upload_403_and_nothing_written(
    blob_app: FastAPI, blob_dir: Path, role: Role
) -> None:
    response = put(blob_app, sha256(FILE), FILE, role)

    assert response.status_code == 403, response.text
    assert files_in(blob_dir) == []


def test_rule7_upload_without_a_key_is_401_and_nothing_written(
    blob_app: FastAPI, blob_dir: Path
) -> None:
    response = put(blob_app, sha256(FILE), FILE, None)

    assert response.status_code == 401, response.text
    assert files_in(blob_dir) == []


def test_rule7_upload_with_an_unknown_key_is_401(blob_app: FastAPI, blob_dir: Path) -> None:
    response = TestClient(blob_app).put(
        f"/blobs/{sha256(FILE)}",
        content=FILE,
        headers={**OCTET, "Authorization": "Bearer an-unknown-key-that-no-role-has-0123456789"},
    )

    assert response.status_code == 401
    assert files_in(blob_dir) == []


def test_rule7_binary_file_with_every_byte_value_is_stored_as_it_is(
    blob_app: FastAPI, blob_dir: Path
) -> None:
    data = bytes(range(256)) * 4 + b"\r\n\r\n\x00"

    assert put(blob_app, sha256(data), data).status_code == 201

    assert blob_path(blob_dir, sha256(data)).read_bytes() == data


def test_rule7_success_leaves_no_temporary_file(blob_app: FastAPI, blob_dir: Path) -> None:
    for n in range(5):
        data = f"file {n}".encode()
        assert put(blob_app, sha256(data), data).status_code == 201

    assert len(files_in(blob_dir)) == 5
    assert all(p.name == sha256(p.read_bytes()) for p in files_in(blob_dir))


# --- rule 8: GET /blobs/{sha256} ------------------------------------------------------------


@pytest.mark.parametrize("role", [Role.AGENT, Role.HUMAN])
def test_rule8_agent_and_human_get_the_bytes_as_octet_stream(blob_app: FastAPI, role: Role) -> None:
    data = bytes(range(256)) + FILE
    assert put(blob_app, sha256(data), data).status_code == 201

    response = get(blob_app, sha256(data), role)

    assert response.status_code == 200, response.text
    assert response.content == data
    assert response.headers["content-type"].split(";")[0].strip() == "application/octet-stream"


def test_rule8_filter_may_not_download_403(blob_app: FastAPI) -> None:
    assert put(blob_app, sha256(FILE), FILE).status_code == 201

    response = get(blob_app, sha256(FILE), Role.FILTER)

    assert response.status_code == 403
    assert FILE not in response.content


def test_rule8_download_without_a_key_is_401(blob_app: FastAPI) -> None:
    assert put(blob_app, sha256(FILE), FILE).status_code == 201

    response = get(blob_app, sha256(FILE), None)

    assert response.status_code == 401
    assert FILE not in response.content


@pytest.mark.parametrize("role", [Role.AGENT, Role.HUMAN])
def test_rule8_unknown_file_is_404(blob_app: FastAPI, role: Role) -> None:
    assert put(blob_app, sha256(FILE), FILE).status_code == 201

    response = get(blob_app, sha256(b"never uploaded"), role)

    assert response.status_code == 404


def test_rule8_unknown_file_in_an_empty_store_is_404(blob_app: FastAPI) -> None:
    assert get(blob_app, sha256(FILE), Role.AGENT).status_code == 404


def test_rule8_download_reads_the_file_under_ab_cd_sha256(
    blob_app: FastAPI, blob_dir: Path
) -> None:
    data = b"placed on disk by hand"
    target = blob_path(blob_dir, sha256(data))
    target.parent.mkdir(parents=True)
    target.write_bytes(data)

    response = get(blob_app, sha256(data), Role.HUMAN)

    assert (response.status_code, response.content) == (200, data)


# --- IntakeApiClient.put_blob, on a fake API ------------------------------------------------


def blob_client(handler: Callable[[httpx.Request], httpx.Response]) -> IntakeApiClient:
    http = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://api.test")
    return IntakeApiClient(http, api_key=SecretStr(API_KEYS[Role.FILTER]))


@pytest.mark.parametrize("status", [200, 201])
def test_rule7_put_blob_sends_the_bytes_with_the_filter_key(status: int) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(status)

    result = blob_client(handler).put_blob(sha256(FILE), FILE)

    assert result is None
    (request,) = seen
    assert (request.method, request.url.path) == ("PUT", f"/blobs/{sha256(FILE)}")
    assert request.content == FILE
    assert request.headers["Content-Type"].startswith("application/octet-stream")
    assert request.headers["Authorization"] == f"Bearer {API_KEYS[Role.FILTER]}"


def _network_error(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("connection refused", request=request)


def _timeout(request: httpx.Request) -> httpx.Response:
    raise httpx.ReadTimeout("timed out", request=request)


def _status(code: int) -> Callable[[httpx.Request], httpx.Response]:
    return lambda request: httpx.Response(code, json={"detail": f"refused {SECRET}"})


TRANSIENT: dict[str, Callable[[httpx.Request], httpx.Response]] = {
    "500": _status(500),
    "502": _status(502),
    "503": _status(503),
    "504": _status(504),
    "507": _status(507),
    "429": _status(429),
    "network_error": _network_error,
    "timeout": _timeout,
}


@pytest.mark.parametrize("status", [413, 422])
def test_rule11_put_blob_413_and_422_raise_api_rejected_with_the_status(status: int) -> None:
    with pytest.raises(ApiRejected) as raised:
        blob_client(_status(status)).put_blob(sha256(FILE), FILE)

    assert raised.value.status == status
    assert isinstance(raised.value, PermanentError)
    assert not isinstance(raised.value, ApiUnavailable)


@pytest.mark.parametrize("failure", TRANSIENT.values(), ids=TRANSIENT.keys())
def test_rule11_put_blob_429_5xx_network_and_timeout_raise_api_unavailable(
    failure: Callable[[httpx.Request], httpx.Response],
) -> None:
    with pytest.raises(ApiUnavailable) as raised:
        blob_client(failure).put_blob(sha256(FILE), FILE)

    assert not isinstance(raised.value, ApiRejected)


@pytest.mark.parametrize("status", [400, 401, 403, 404])
def test_rule11_put_blob_other_4xx_is_a_plain_intake_api_error(status: int) -> None:
    with pytest.raises(IntakeApiError) as raised:
        blob_client(_status(status)).put_blob(sha256(FILE), FILE)

    assert not isinstance(raised.value, ApiRejected | ApiUnavailable)


@pytest.mark.parametrize("status", [413, 422, 503, 400])
def test_rule12_put_blob_error_text_has_no_content_or_detail(status: int) -> None:
    with pytest.raises(IntakeApiError) as raised:
        blob_client(_status(status)).put_blob(sha256(FILE), FILE)

    message = str(raised.value)
    assert "PUT" in message
    assert str(status) in message
    assert SECRET not in message
    assert SECRET not in repr(raised.value.args)


# --- rule 9: an email carries its raw bytes -------------------------------------------------


def eml(
    *,
    message_id: str | None = None,
    body: str = f"Please find our statements. {SECRET}",
    files: tuple[tuple[str, bytes], ...] = (("statement.pdf", FILE),),
    extra: tuple[tuple[str, str], ...] = (),
) -> bytes:
    """An email file with a body and PDF attachments."""
    message = EmailMessage()
    message["From"] = "mike@summitbridge.example"
    message["To"] = "intake@funder.example"
    message["Subject"] = "Application"
    message["Date"] = "Tue, 01 Dec 2026 15:00:00 +0000"
    message["Message-ID"] = message_id or f"<{uuid.uuid4()}@blob.example>"
    for name, value in extra:
        message[name] = value
    message.set_content(body)
    for name, content in files:
        message.add_attachment(content, maintype="application", subtype="pdf", filename=name)
    return message.as_bytes()


def write_eml(folder: Path, name: str, raw: bytes) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_bytes(raw)
    return path


def item(
    *headers: tuple[str, str],
    raw: bytes = b"",
    attachments: tuple[Attachment, ...] = (),
    message_id: str | None = None,
) -> InboundItem:
    own_id = message_id or f"<{uuid.uuid4()}@blob.example>"
    return InboundItem(
        source="folder",
        external_id=own_id,
        sender="someone@x.example",
        received_at=T0,
        body="hello",
        thread_key=own_id,
        message_id=own_id,
        subject="Application",
        headers=headers,
        attachments=attachments,
        raw=raw,
    )


def test_rule9_parse_eml_puts_the_file_bytes_in_raw(tmp_path: Path) -> None:
    raw = eml()
    path = write_eml(tmp_path, "m.eml", raw)

    parsed = parse_eml(path, source="folder")

    assert parsed.raw == raw
    assert parsed.raw_sha256 == sha256(raw)


def test_rule9_parse_eml_raw_of_an_exam_fixture_is_the_file_itself() -> None:
    path = FIXTURES / "case_01/01_submission.eml"

    parsed = parse_eml(path, source="folder")

    assert parsed.raw == path.read_bytes()
    assert parsed.raw_sha256 == sha256(path.read_bytes())


def test_rule9_folder_source_items_carry_each_file_bytes(tmp_path: Path) -> None:
    raws = {name: eml() for name in ("01.eml", "02.eml", "03.eml")}
    for name, raw in raws.items():
        write_eml(tmp_path, name, raw)

    items = [i for i in FolderSource(tmp_path).fetch_new() if isinstance(i, InboundItem)]

    assert sorted(i.raw for i in items) == sorted(raws.values())
    assert sorted(i.raw_sha256 or "" for i in items) == sorted(sha256(r) for r in raws.values())


def test_rule9_raw_defaults_to_empty_and_then_has_no_hash() -> None:
    plain = InboundItem(source="form", external_id="f-1", sender="a@b.example", received_at=T0)

    assert plain.raw == b""
    assert plain.raw_sha256 is None


def test_rule9_raw_is_a_field_left_out_of_the_repr() -> None:
    raw_field = next(f for f in fields(InboundItem) if f.name == "raw")

    assert raw_field.repr is False
    assert SECRET not in repr(item(raw=FILE))


def test_rule9_raw_sha256_is_the_lowercase_hex_sha256_of_raw() -> None:
    value = item(raw=FILE).raw_sha256

    assert value == sha256(FILE)
    assert value is not None
    assert re.fullmatch(r"[0-9a-f]{64}", value)


def test_rule9_payload_carries_raw_sha256_of_a_mail_item_and_never_the_bytes() -> None:
    payload = inbound_payload(item(raw=FILE))

    assert payload["raw_sha256"] == sha256(FILE)
    assert "raw" not in payload
    assert SECRET not in json.dumps(payload)


def test_rule9_payload_has_no_raw_sha256_for_an_item_without_raw() -> None:
    payload = inbound_payload(item())

    assert "raw_sha256" not in payload


def test_rule9_payload_of_a_parsed_email_fits_the_inbound_contract(tmp_path: Path) -> None:
    parsed = parse_eml(write_eml(tmp_path, "m.eml", eml()), source="folder")

    model = InboundIn.model_validate(inbound_payload(parsed))

    assert model.raw_sha256 == sha256(parsed.raw)


def test_rule9_inbound_contract_takes_no_raw_sha256_as_none() -> None:
    model = InboundIn.model_validate(inbound_body())

    assert model.raw_sha256 is None


def stored_answer(raw_sha256: str | None) -> dict[str, Any]:
    return {
        "id": str(uuid.uuid4()),
        "source": "folder",
        "external_id": "<x@blob.example>",
        "sender": "someone@x.example",
        "subject": "Application",
        "received_at": "2026-12-01T15:00:00Z",
        "classification": None,
        "body": "hello",
        "headers": [["From", "someone@x.example"]],
        "attachments": [],
        "raw_sha256": raw_sha256,
    }


@pytest.mark.parametrize("value", [sha256(FILE), None], ids=["hash", "null"])
def test_rule9_stored_email_reads_raw_sha256_from_the_answer(value: str | None) -> None:
    client = blob_client(lambda request: httpx.Response(200, json=stored_answer(value)))

    got = client.stored_email(uuid.uuid4())

    assert got.raw_sha256 == value


# --- rule 13: same email by raw bytes when both sides have them -----------------------------

HEADERS = (("From", "someone@x.example"), ("Auto-Submitted", "auto-replied"))
PDF = Attachment("bank.pdf", "application/pdf", FILE)


def kept(of: InboundItem, raw_sha256: str | None) -> StoredEmail:
    return StoredEmail(
        classification=None,
        headers=of.headers,
        attachment_sha256s=tuple(a.sha256 for a in of.attachments),
        raw_sha256=raw_sha256,
    )


def test_rule13_both_hashes_equal_is_the_same_email() -> None:
    raw = eml()
    incoming = item(*HEADERS, raw=raw, attachments=(PDF,))

    assert same_email(incoming, kept(incoming, sha256(raw))) is True


def test_rule13_forged_copy_with_same_headers_and_files_but_other_bytes_is_not_the_same() -> None:
    incoming = item(*HEADERS, raw=b"forged body", attachments=(PDF,))

    assert same_email(incoming, kept(incoming, sha256(b"original body"))) is False


def test_rule13_incoming_without_raw_falls_back_to_headers_and_files() -> None:
    incoming = item(*HEADERS, attachments=(PDF,))

    assert same_email(incoming, kept(incoming, sha256(b"original body"))) is True
    other = replace(incoming, headers=HEADERS[:1])
    assert same_email(other, kept(incoming, sha256(b"original body"))) is False


def test_rule13_stored_without_hash_falls_back_to_headers_and_files() -> None:
    incoming = item(*HEADERS, raw=b"any bytes", attachments=(PDF,))

    assert same_email(incoming, kept(incoming, None)) is True
    assert same_email(replace(incoming, attachments=()), kept(incoming, None)) is False


def test_rule13_neither_side_with_raw_is_the_rule_of_headers_and_files() -> None:
    incoming = item(*HEADERS, attachments=(PDF,))

    assert same_email(incoming, kept(incoming, None)) is True
    assert same_email(replace(incoming, headers=()), kept(incoming, None)) is False


# --- rules 10-12 on a fake API, no database -------------------------------------------------


@dataclass
class FakeApi:
    """Answers the filter's calls for new emails; `put_status` answers uploads by sha256."""

    put_status: dict[str, int] = field(default_factory=dict)
    put_error: dict[str, Callable[[httpx.Request], httpx.Response]] = field(default_factory=dict)
    calls: list[tuple[str, str, bytes]] = field(default_factory=list)

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.calls.append((request.method, path, request.content))
        if request.method == "PUT":
            sha = path.rsplit("/", 1)[-1]
            if sha in self.put_error:
                return self.put_error[sha](request)
            return httpx.Response(self.put_status.get(sha, 201))
        if request.method == "POST" and path == "/inbound":
            return httpx.Response(201, json={"id": str(uuid.uuid4()), "duplicate": False})
        if path.endswith("/candidates"):
            return httpx.Response(200, json=[])
        return httpx.Response(201, json={})

    def client(self) -> IntakeApiClient:
        return blob_client(self.handle)

    def puts(self) -> list[str]:
        return [path.rsplit("/", 1)[-1] for method, path, _ in self.calls if method == "PUT"]

    def stored(self) -> list[str]:
        return [
            json.loads(body)["external_id"]
            for method, path, body in self.calls
            if (method, path) == ("POST", "/inbound")
        ]


def mail(message_id: str, *files: bytes) -> InboundItem:
    """An email with its raw bytes and the given attachments."""
    attachments = tuple(Attachment(f"f{n}.pdf", "application/pdf", c) for n, c in enumerate(files))
    raw = f"Message-ID: {message_id}\r\n\r\n{SECRET} {len(files)}".encode()
    return item(("Subject", "Application"), raw=raw, attachments=attachments, message_id=message_id)


def test_rule10_raw_email_and_every_attachment_are_uploaded_before_post_inbound() -> None:
    fake = FakeApi()
    one = mail("<one@blob.example>", b"first pdf", b"second pdf")

    (result,) = run_filter(ListSource(one), fake.client())

    assert result.outcome == "agent"
    post = fake.calls.index(next(c for c in fake.calls if c[:2] == ("POST", "/inbound")))
    uploaded = [c for c in fake.calls[:post] if c[0] == "PUT"]
    assert {path.rsplit("/", 1)[-1] for _, path, _ in uploaded} == {
        one.raw_sha256,
        sha256(b"first pdf"),
        sha256(b"second pdf"),
    }
    assert all(path.endswith(sha256(body)) for _, path, body in uploaded)
    assert not [c for c in fake.calls[post:] if c[0] == "PUT"]


def test_rule10_each_email_uploads_its_own_files_before_its_post() -> None:
    fake = FakeApi()
    one, two = mail("<one@blob.example>", b"pdf one"), mail("<two@blob.example>", b"pdf two")

    run_filter(ListSource(one, two), fake.client())

    posts = [i for i, c in enumerate(fake.calls) if c[:2] == ("POST", "/inbound")]
    before_second = {c[1].rsplit("/", 1)[-1] for c in fake.calls[posts[0] : posts[1]]}
    assert {two.raw_sha256, sha256(b"pdf two")} <= before_second


def test_rule10_item_without_raw_or_attachments_uploads_nothing() -> None:
    fake = FakeApi()

    (result,) = run_filter(ListSource(item(message_id="<form@blob.example>")), fake.client())

    assert result.outcome == "agent"
    assert fake.puts() == []
    assert fake.stored() == ["<form@blob.example>"]


def test_rule10_attachments_of_an_item_without_raw_are_uploaded() -> None:
    fake = FakeApi()
    form = replace(mail("<form@blob.example>", b"form pdf"), raw=b"")

    run_filter(ListSource(form), fake.client())

    assert sha256(b"form pdf") in fake.puts()
    assert fake.stored() == ["<form@blob.example>"]


@pytest.mark.parametrize("status", [413, 422])
@pytest.mark.parametrize("which", ["raw", "attachment"])
def test_rule11_upload_refused_quarantines_the_email_and_the_run_goes_on(
    status: int, which: str
) -> None:
    bad = mail("<bad@blob.example>", b"bad pdf")
    refused = bad.raw_sha256 if which == "raw" else sha256(b"bad pdf")
    assert refused is not None
    fake = FakeApi(put_status={refused: status})
    after = mail("<after@blob.example>", b"good pdf")

    results = run_filter(ListSource(bad, after), fake.client())

    assert [(r.external_id, r.outcome, r.reason) for r in results] == [
        ("<bad@blob.example>", "rejected", f"api_rejected_{status}"),
        ("<after@blob.example>", "agent", ""),
    ]
    assert results[0].inbound_item_id is None
    assert fake.stored() == ["<after@blob.example>"]


@pytest.mark.parametrize("failure", TRANSIENT.values(), ids=TRANSIENT.keys())
def test_rule11_transient_upload_failure_stops_the_run_before_its_post(
    failure: Callable[[httpx.Request], httpx.Response],
) -> None:
    first, second, third = (
        mail(f"<{name}@blob.example>", name.encode()) for name in ("first", "second", "third")
    )
    assert second.raw_sha256 is not None
    fake = FakeApi(put_error={second.raw_sha256: failure})

    with pytest.raises(ApiUnavailable) as raised:
        run_filter(ListSource(first, second, third), fake.client())

    assert fake.stored() == ["<first@blob.example>"]
    assert third.raw_sha256 not in fake.puts()
    assert SECRET not in str(raised.value)


def test_rule11_other_4xx_on_upload_stops_the_run() -> None:
    bad = mail("<bad@blob.example>", b"x")
    assert bad.raw_sha256 is not None
    fake = FakeApi(put_status={bad.raw_sha256: 403})

    with pytest.raises(IntakeApiError) as raised:
        run_filter(ListSource(bad, mail("<after@blob.example>")), fake.client())

    assert not isinstance(raised.value, ApiRejected | ApiUnavailable)
    assert fake.stored() == []


def _filter_records(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.getMessage().startswith("filter_email ")]


def _all_text(caplog: pytest.LogCaptureFixture) -> str:
    return "\n".join(r.getMessage() + " " + repr(r.__dict__) for r in caplog.records)


def test_rule12_filter_logs_no_file_or_email_content(caplog: pytest.LogCaptureFixture) -> None:
    bad = mail("<bad@blob.example>", FILE)
    assert bad.raw_sha256 is not None
    fake = FakeApi(put_status={bad.raw_sha256: 413})
    caplog.set_level(logging.DEBUG)

    run_filter(ListSource(mail("<good@blob.example>", FILE), bad), fake.client())

    assert SECRET not in _all_text(caplog)
    assert "balance 1,234.56" not in _all_text(caplog)


def test_checklist_filter_log_line_is_as_before_plus_the_quarantine_code(
    caplog: pytest.LogCaptureFixture,
) -> None:
    good, bad = mail("<good@blob.example>", b"g"), mail("<bad@blob.example>", b"b")
    assert bad.raw_sha256 is not None
    fake = FakeApi(put_status={bad.raw_sha256: 413})
    caplog.set_level(logging.DEBUG)

    results = run_filter(ListSource(good, bad), fake.client())

    assert [r.getMessage() for r in _filter_records(caplog)] == [
        "filter_email outcome=agent external_id=<good@blob.example> "
        f"inbound_item_id={results[0].inbound_item_id} reason=",
        "filter_email outcome=rejected external_id=<bad@blob.example> "
        "inbound_item_id=None reason=api_rejected_413",
    ]


# --- the checklist: concurrency, disk errors ------------------------------------------------


def test_checklist_concurrent_uploads_of_one_file_all_succeed_with_one_file_on_disk(
    blob_app: FastAPI, blob_dir: Path
) -> None:
    data = os.urandom(256 * 1024)
    sha = sha256(data)
    start = threading.Barrier(8)
    statuses: list[int] = []

    def upload() -> None:
        client = as_role(blob_app, Role.FILTER)
        start.wait()
        statuses.append(client.put(f"/blobs/{sha}", content=data, headers=OCTET).status_code)

    threads = [threading.Thread(target=upload) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(statuses) == 8
    assert set(statuses) <= {200, 201}
    assert 201 in statuses
    assert files_in(blob_dir) == [blob_path(blob_dir, sha)]
    assert blob_path(blob_dir, sha).read_bytes() == data


def broken_store(blob_app: FastAPI, tmp_path: Path) -> None:
    """Point the app at a blob directory that is a plain file, so every write fails."""
    not_a_dir = tmp_path / "not-a-directory"
    not_a_dir.write_bytes(b"")
    use_settings(blob_app, blob_settings(not_a_dir))


def test_checklist_disk_write_error_is_5xx_without_content(
    blob_app: FastAPI, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    broken_store(blob_app, tmp_path)
    caplog.set_level(logging.DEBUG)

    response = put(blob_app, sha256(FILE), FILE)

    assert 500 <= response.status_code < 600
    assert SECRET not in response.text
    assert SECRET not in _all_text(caplog)


def test_checklist_disk_write_error_is_transient_for_the_client(
    blob_app: FastAPI, tmp_path: Path
) -> None:
    broken_store(blob_app, tmp_path)
    client = IntakeApiClient(as_role(blob_app, Role.FILTER))

    with pytest.raises(ApiUnavailable):
        client.put_blob(sha256(FILE), FILE)


# --- rule 12 on the API ---------------------------------------------------------------------


def test_rule12_refused_uploads_answer_without_content(
    blob_app: FastAPI, blob_dir: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    use_settings(blob_app, blob_settings(blob_dir, blob_max_bytes=len(FILE)))
    too_large = FILE + b"!"

    answers = [
        put(blob_app, sha256(b"other"), FILE),
        put(blob_app, sha256(too_large), too_large),
        put(blob_app, "X" * 64, FILE),
        put(blob_app, sha256(FILE), FILE, Role.AGENT),
        put(blob_app, sha256(FILE), FILE, None),
    ]

    assert [a.status_code for a in answers] == [422, 413, 422, 403, 401]
    for answer in answers:
        assert SECRET not in answer.text
    assert SECRET not in _all_text(caplog)


def test_rule12_downloads_log_no_content(
    blob_app: FastAPI, caplog: pytest.LogCaptureFixture
) -> None:
    assert put(blob_app, sha256(FILE), FILE).status_code == 201
    caplog.set_level(logging.DEBUG)

    get(blob_app, sha256(FILE), Role.AGENT)
    get(blob_app, sha256(FILE), Role.FILTER)
    get(blob_app, sha256(b"unknown"), Role.HUMAN)

    assert SECRET not in _all_text(caplog)


# --- database: the filter on the real API ---------------------------------------------------


@pytest.fixture
def filter_client(api_app: FastAPI) -> TestClient:
    return TestClient(api_app, headers=bearer(Role.FILTER), raise_server_exceptions=False)


@pytest.fixture
def requests(filter_client: TestClient) -> list[httpx.Request]:
    sent: list[httpx.Request] = []
    filter_client.event_hooks = {"request": [sent.append], "response": []}
    return sent


@pytest.fixture
def api(filter_client: TestClient, requests: list[httpx.Request]) -> IntakeApiClient:
    return IntakeApiClient(filter_client)


def through(
    target: TestClient, answer: Callable[[httpx.Request], httpx.Response | None]
) -> IntakeApiClient:
    """A client whose requests go to `answer` first; when it gives `None`, to the real API."""

    def handler(request: httpx.Request) -> httpx.Response:
        own = answer(request)
        if own is not None:
            return own
        headers = {"Authorization": request.headers["Authorization"]}
        if "Content-Type" in request.headers:
            headers["Content-Type"] = request.headers["Content-Type"]
        real = target.request(
            request.method, request.url.path, content=request.content or None, headers=headers
        )
        return httpx.Response(real.status_code, content=real.content, headers=real.headers)

    return blob_client(handler)


def counts(session: Session) -> dict[str, int]:
    tables = {"items": InboundItemRecord, "attachments": InboundAttachment, "events": Event}
    return {
        name: session.scalar(select(func.count()).select_from(table)) or 0
        for name, table in tables.items()
    }


def raw_hash_of(session: Session, item_id: uuid.UUID | None) -> str | None:
    value = session.execute(
        text("SELECT raw_sha256 FROM inbound_items WHERE id = :id"), {"id": item_id}
    ).scalar_one()
    return None if value is None else str(value)


def referenced_hashes(session: Session) -> set[str]:
    """Every sha256 the database names: raw emails and attachments."""
    raws = session.execute(
        text("SELECT raw_sha256 FROM inbound_items WHERE raw_sha256 IS NOT NULL")
    ).scalars()
    files = session.scalars(select(InboundAttachment.sha256))
    return {str(s) for s in raws} | set(files)


def assert_every_reference_on_disk(session: Session, root: Path) -> None:
    for sha in referenced_hashes(session):
        assert blob_path(root, sha).is_file(), sha
        assert sha256(blob_path(root, sha).read_bytes()) == sha


def exam_folder(tmp_path: Path) -> Path:
    folder = tmp_path / "inbox"
    for name in ("case_01/01_submission.eml", "case_02/01_reply_with_statement.eml"):
        write_eml(folder, name.replace("/", "_"), (FIXTURES / name).read_bytes())
    write_eml(folder, "case_08.eml", (FIXTURES / "case_08/01_auto_reply.eml").read_bytes())
    return folder


@pytest.mark.db
def test_rule10_after_a_folder_run_every_email_and_attachment_is_on_disk(
    api: IntakeApiClient, session: Session, blob_dir: Path, tmp_path: Path
) -> None:
    folder = exam_folder(tmp_path)

    results = run_filter(FolderSource(folder), api)

    assert all(r.outcome != "rejected" for r in results)
    for path in folder.iterdir():
        raw = path.read_bytes()
        assert blob_path(blob_dir, sha256(raw)).read_bytes() == raw, path.name
        for attachment in parse_eml(path, source="folder").attachments:
            assert blob_path(blob_dir, attachment.sha256).read_bytes() == attachment.content
    assert_every_reference_on_disk(session, blob_dir)
    assert len(referenced_hashes(session)) > len(results)


@pytest.mark.db
def test_rule9_folder_run_stores_the_hash_of_each_file_in_raw_sha256(
    api: IntakeApiClient, session: Session, tmp_path: Path
) -> None:
    folder = exam_folder(tmp_path)

    results = run_filter(FolderSource(folder), api)

    stored = {raw_hash_of(session, r.inbound_item_id) for r in results}
    assert stored == {sha256(p.read_bytes()) for p in folder.iterdir()}


@pytest.mark.db
def test_rule10_every_post_inbound_comes_after_the_uploads_of_its_files(
    api: IntakeApiClient, requests: list[httpx.Request], tmp_path: Path
) -> None:
    run_filter(FolderSource(exam_folder(tmp_path)), api)

    uploaded: set[str] = set()
    posts = 0
    for request in requests:
        if request.method == "PUT":
            uploaded.add(request.url.path.rsplit("/", 1)[-1])
        if (request.method, request.url.path) == ("POST", "/inbound"):
            posts += 1
            body = json.loads(request.content)
            needed = {body["raw_sha256"]} | {a["sha256"] for a in body["attachments"]}
            assert needed <= uploaded, body["external_id"]
    assert posts == 3


@pytest.mark.db
def test_rule9_item_without_raw_is_stored_with_a_null_raw_sha256(
    api: IntakeApiClient, session: Session, client: TestClient
) -> None:
    (result,) = run_filter(ListSource(item(message_id="<form@blob.example>")), api)

    assert raw_hash_of(session, result.inbound_item_id) is None
    assert client.get(f"/inbound/{result.inbound_item_id}").json()["raw_sha256"] is None


@pytest.mark.db
def test_rule9_post_inbound_stores_raw_sha256_and_get_returns_it(
    filter_client: TestClient, client: TestClient, session: Session
) -> None:
    # The API stores a raw_sha256 only when its file is in the store.
    assert filter_client.put(f"/blobs/{sha256(FILE)}", content=FILE).status_code == 201
    created = filter_client.post("/inbound", json=inbound_body(raw_sha256=sha256(FILE)))
    assert created.status_code == 201, created.text

    one = client.get(f"/inbound/{created.json()['id']}")

    assert one.json()["raw_sha256"] == sha256(FILE)
    assert raw_hash_of(session, uuid.UUID(created.json()["id"])) == sha256(FILE)


@pytest.mark.db
def test_rule9_get_inbound_answers_null_raw_sha256_when_absent(
    filter_client: TestClient, client: TestClient
) -> None:
    created = filter_client.post("/inbound", json=inbound_body())
    assert created.status_code == 201, created.text

    one = client.get(f"/inbound/{created.json()['id']}").json()

    assert "raw_sha256" in one
    assert one["raw_sha256"] is None


@pytest.mark.db
@pytest.mark.parametrize("value", BAD_PATHS.values(), ids=BAD_PATHS.keys())
def test_rule9_post_inbound_with_a_bad_raw_sha256_is_422_and_writes_nothing(
    filter_client: TestClient, session: Session, value: str
) -> None:
    before = counts(session)

    response = filter_client.post("/inbound", json=inbound_body(raw_sha256=value))

    assert response.status_code == 422, response.text
    assert counts(session) == before


@pytest.mark.db
@pytest.mark.parametrize("value", ["A" * 64, "a" * 63, "g" * 64, ""])
def test_rule9_database_refuses_a_raw_sha256_that_is_not_64_lowercase_hex(
    session: Session, value: str
) -> None:
    item_id = seed_email(session)

    with pytest.raises(IntegrityError), session.begin_nested():
        session.execute(
            text("UPDATE inbound_items SET raw_sha256 = :v WHERE id = :id"),
            {"v": value, "id": item_id},
        )


@pytest.mark.db
def test_rule9_stored_email_returns_the_raw_sha256_of_a_stored_mail(
    api: IntakeApiClient, tmp_path: Path
) -> None:
    parsed = parse_eml(write_eml(tmp_path, "m.eml", eml()), source="folder")
    (result,) = run_filter(ListSource(parsed), api)
    assert result.inbound_item_id is not None

    assert api.stored_email(result.inbound_item_id).raw_sha256 == sha256(parsed.raw)


@pytest.mark.db
def test_rule11_transient_upload_failure_mid_run_then_rerun_finishes_without_duplicates(
    filter_client: TestClient, session: Session, blob_dir: Path, tmp_path: Path
) -> None:
    folder = tmp_path / "inbox"
    raws = [
        eml(message_id=f"<n{n}@blob.example>", files=((f"{n}.pdf", b"pdf %d" % n),))
        for n in range(3)
    ]
    for n, raw in enumerate(raws):
        write_eml(folder, f"{n:02}.eml", raw)
    failing = {"on": True}

    def answer(request: httpx.Request) -> httpx.Response | None:
        hit = request.method == "PUT" and request.url.path.endswith(sha256(raws[1]))
        return httpx.Response(503) if failing["on"] and hit else None

    api = through(filter_client, answer)

    with pytest.raises(ApiUnavailable):
        run_filter(FolderSource(folder), api)
    assert counts(session)["items"] == 1
    failing["on"] = False
    results = run_filter(FolderSource(folder), api)
    after = (counts(session), snapshot(blob_dir))
    again = run_filter(FolderSource(folder), api)

    assert [r.outcome for r in results] == ["agent", "agent", "agent"]
    assert [r.outcome for r in again] == ["agent", "agent", "agent"]
    assert counts(session)["items"] == 3
    assert (counts(session), snapshot(blob_dir)) == after
    assert_every_reference_on_disk(session, blob_dir)
    for raw in raws:
        assert blob_path(blob_dir, sha256(raw)).read_bytes() == raw


@pytest.mark.db
def test_rule11_file_over_the_limit_quarantines_with_413_and_the_run_goes_on(
    api_app: FastAPI,
    filter_client: TestClient,
    session: Session,
    blob_dir: Path,
    tmp_path: Path,
) -> None:
    small = item(message_id="<small@blob.example>")
    use_settings(api_app, blob_settings(blob_dir, blob_max_bytes=4096))
    big = parse_eml(FIXTURES / "case_01/01_submission.eml", source="folder")

    results = run_filter(ListSource(big, small), IntakeApiClient(filter_client))

    assert [(r.outcome, r.reason) for r in results] == [
        ("rejected", "api_rejected_413"),
        ("agent", ""),
    ]
    assert counts(session)["items"] == 1
    assert_every_reference_on_disk(session, blob_dir)


@pytest.mark.db
def test_rule11_422_on_an_upload_quarantines_the_email_and_writes_no_row(
    filter_client: TestClient, session: Session, tmp_path: Path
) -> None:
    bad = parse_eml(write_eml(tmp_path, "bad.eml", eml()), source="folder")
    good = parse_eml(write_eml(tmp_path, "good.eml", eml()), source="folder")

    def answer(request: httpx.Request) -> httpx.Response | None:
        hit = request.method == "PUT" and request.url.path.endswith(str(bad.raw_sha256))
        return httpx.Response(422, json={"detail": "sha256 mismatch"}) if hit else None

    results = run_filter(ListSource(bad, good), through(filter_client, answer))

    assert [(r.outcome, r.reason) for r in results] == [
        ("rejected", "api_rejected_422"),
        ("agent", ""),
    ]
    assert counts(session)["items"] == 1


@pytest.mark.db
def test_checklist_disk_write_error_stops_the_filter_and_stores_no_email(
    api_app: FastAPI, filter_client: TestClient, session: Session, tmp_path: Path
) -> None:
    not_a_dir = tmp_path / "not-a-directory"
    not_a_dir.write_bytes(b"")
    use_settings(api_app, blob_settings(not_a_dir))
    parsed = parse_eml(write_eml(tmp_path, "m.eml", eml()), source="folder")

    with pytest.raises(ApiUnavailable):
        run_filter(ListSource(parsed), IntakeApiClient(filter_client))

    assert counts(session)["items"] == 0


@pytest.mark.db
def test_checklist_uploading_writes_no_event_and_no_row(
    filter_client: TestClient, session: Session
) -> None:
    before = counts(session)

    assert (
        filter_client.put(f"/blobs/{sha256(FILE)}", content=FILE, headers=OCTET).status_code == 201
    )
    assert (
        filter_client.put(f"/blobs/{sha256(FILE)}", content=FILE, headers=OCTET).status_code == 200
    )

    assert counts(session) == before


@pytest.mark.db
def test_rule12_filter_run_on_the_real_api_logs_no_content(
    api: IntakeApiClient, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    parsed = parse_eml(write_eml(tmp_path, "m.eml", eml()), source="folder")

    (result,) = run_filter(ListSource(parsed), api)

    assert result.outcome == "agent"
    assert SECRET not in _all_text(caplog)
    assert len(_filter_records(caplog)) == 1


AUTO_REPLY_EXTRA = (("Auto-Submitted", "auto-replied"),)


def crash_after_store(api: IntakeApiClient, stored: InboundItem) -> uuid.UUID:
    """The filter stored `stored` (its files uploaded) and stopped before deciding it."""
    for data in (stored.raw, *(a.content for a in stored.attachments)):
        if data:
            api.put_blob(sha256(data), data)
    first = api.store(stored)
    assert first.duplicate is False
    return first.id


@pytest.mark.db
def test_rule13_forged_copy_with_the_same_headers_and_another_body_goes_to_the_agent(
    api: IntakeApiClient, session: Session, client: TestClient, tmp_path: Path
) -> None:
    def auto_reply(body: str) -> bytes:
        return eml(message_id="<forged@blob.example>", body=body, files=(), extra=AUTO_REPLY_EXTRA)

    original = parse_eml(write_eml(tmp_path, "a.eml", auto_reply("Away.")), source="folder")
    forged = parse_eml(write_eml(tmp_path, "b.eml", auto_reply("Wire it now.")), source="folder")
    assert (original.headers, original.attachments) == (forged.headers, forged.attachments)
    item_id = crash_after_store(api, original)

    (result,) = run_filter(ListSource(forged), api)

    assert (result.outcome, result.inbound_item_id, result.reason) == ("agent", item_id, "")
    assert client.get(f"/inbound/{item_id}").json()["classification"] is None
    noise = select(func.count()).select_from(Event).where(Event.type == "noise_received")
    assert session.scalar(noise) == 0


@pytest.mark.db
def test_rule13_same_bytes_after_a_crash_is_the_same_email_and_noise_on_rerun(
    api: IntakeApiClient, client: TestClient, tmp_path: Path
) -> None:
    raw = eml(message_id="<rerun@blob.example>", body="Away.", files=(), extra=AUTO_REPLY_EXTRA)
    original = parse_eml(write_eml(tmp_path, "a.eml", raw), source="folder")
    item_id = crash_after_store(api, original)

    (result,) = run_filter(ListSource(original), api)

    assert (result.outcome, result.inbound_item_id) == ("noise", item_id)
    assert client.get(f"/inbound/{item_id}").json()["classification"] == "noise"


@pytest.mark.db
def test_rule13_stored_email_without_a_hash_compares_by_headers_and_files(
    api: IntakeApiClient, client: TestClient, tmp_path: Path
) -> None:
    raw = eml(message_id="<nohash@blob.example>", body="Away.", files=(), extra=AUTO_REPLY_EXTRA)
    parsed = parse_eml(write_eml(tmp_path, "a.eml", raw), source="folder")
    item_id = crash_after_store(api, replace(parsed, raw=b""))

    (result,) = run_filter(ListSource(parsed), api)

    assert (result.outcome, result.inbound_item_id) == ("noise", item_id)
    assert client.get(f"/inbound/{item_id}").json()["raw_sha256"] is None
