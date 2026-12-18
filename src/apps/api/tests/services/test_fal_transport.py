"""fal transport behaviour, replayed over httpx.MockTransport (KRI-1837)."""

from __future__ import annotations

import inspect
import json
import logging
import os
import subprocess
import sys
import time
import typing
import uuid

import httpx
import pytest
from pydantic import SecretStr

from app.config import settings
from app.models import User
from app.services import fal_transport
from app.services.generated_media_consent import (
    GENERATED_MEDIA_CONSENT_VERSION,
    ConsentedCreator,
    require_generated_media_consent,
)

SECRET = "fal-secret-0123456789abcdef"
SUBMIT_JSON = {
    "request_id": "req-0123456789",
    "status_url": "https://queue.fal.run/alibaba/happy-wan/requests/req-0123456789/status",
    "response_url": "https://queue.fal.run/alibaba/happy-wan/requests/req-0123456789",
    "cancel_url": "https://queue.fal.run/alibaba/happy-wan/requests/req-0123456789/cancel",
}


@pytest.fixture(autouse=True)
def fal_key(monkeypatch):
    monkeypatch.setattr(settings, "fal_key", SecretStr(SECRET))
    monkeypatch.setattr(settings, "fal_output_expiry_seconds", 1800)


@pytest.fixture
def creator() -> ConsentedCreator:
    user = User(id=uuid.uuid4(), email="x@test.local")
    user.generated_media_consent_version = GENERATED_MEDIA_CONSENT_VERSION
    return require_generated_media_consent(user)


class Recorder:
    def __init__(self, handler) -> None:
        self.requests: list[httpx.Request] = []
        self._handler = handler
        self.client = httpx.Client(transport=httpx.MockTransport(self._record))

    def _record(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self._handler(request)


def _assert_privacy_headers(request: httpx.Request) -> None:
    assert request.headers["X-Fal-Store-IO"] == "0"
    assert json.loads(request.headers["X-Fal-Object-Lifecycle-Preference"]) == {
        "expiration_duration_seconds": 1800,
        "initial_acl": {"default": "forbid"},
    }
    assert request.headers["Authorization"] == f"Key {SECRET}"


def test_submit_sends_both_privacy_headers_and_returns_queue_urls(creator) -> None:
    rec = Recorder(lambda r: httpx.Response(200, json=SUBMIT_JSON))
    submission = fal_transport.submit(
        creator, "alibaba/happy-wan/prime/text-to-video", {"prompt": "a cup"}, client=rec.client
    )
    (request,) = rec.requests
    assert request.method == "POST"
    assert str(request.url) == "https://queue.fal.run/alibaba/happy-wan/prime/text-to-video"
    assert json.loads(request.content) == {"prompt": "a cup"}
    _assert_privacy_headers(request)
    assert submission.request_id == "req-0123456789"
    assert submission.status_url == SUBMIT_JSON["status_url"]


def test_upload_initiate_carries_privacy_headers_and_put_never_carries_the_key(creator) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "rest.fal.ai":
            return httpx.Response(
                200,
                json={
                    "upload_url": "https://v3.fal.media/files/upload/abc?sig=1",
                    "file_url": "https://v3.fal.media/files/abc/clip.mp4",
                },
            )
        return httpx.Response(200)

    rec = Recorder(handler)
    uploaded = fal_transport.upload_input(
        creator, "clip.mp4", "video/mp4", b"bytes", client=rec.client
    )
    initiate, put = rec.requests
    assert initiate.url.path == "/storage/upload/initiate"
    assert initiate.url.params["storage_type"] == "fal-cdn-v3"
    assert json.loads(initiate.content) == {"file_name": "clip.mp4", "content_type": "video/mp4"}
    _assert_privacy_headers(initiate)
    assert put.method == "PUT" and put.content == b"bytes"
    assert "Authorization" not in put.headers
    assert uploaded.file_url == "https://v3.fal.media/files/abc/clip.mp4"


def test_private_output_is_read_with_a_storage_token(creator) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/storage/auth/token":
            return httpx.Response(200, json={"token": "tok-1", "token_type": "Bearer"})
        assert request.headers["Authorization"] == "Bearer tok-1"
        return httpx.Response(200, content=b"video")

    rec = Recorder(handler)
    assert (
        fal_transport.read_private_output(
            creator, "https://v3.fal.media/files/abc/out.mp4", client=rec.client
        )
        == b"video"
    )
    assert rec.requests[0].headers["Authorization"] == f"Key {SECRET}"


def test_an_output_larger_than_the_caller_accepts_stops_downloading(creator) -> None:
    sent: list[int] = []

    def body():
        for size in [1000] * 50:
            sent.append(size)
            yield b"x" * size

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/storage/auth/token":
            return httpx.Response(200, json={"token": "tok-1"})
        return httpx.Response(200, content=body())

    def read(max_bytes: int) -> bytes:
        return fal_transport.read_private_output(
            creator,
            "https://v3.fal.media/files/abc/out.mp4",
            client=Recorder(handler).client,
            max_bytes=max_bytes,
        )

    with pytest.raises(fal_transport.FalOutputTooLarge):
        read(2500)
    assert len(sent) == 3
    sent.clear()
    assert len(read(50_000)) == 50_000


def test_a_download_has_one_limit_for_the_whole_file(creator, monkeypatch) -> None:
    """Each read is quick, so httpx alone would wait for the end."""
    monkeypatch.setattr(fal_transport, "DOWNLOAD_DEADLINE_S", 0.2, raising=False)
    sent: list[bytes] = []

    def body():
        for _ in range(40):
            time.sleep(0.02)
            sent.append(b"x")
            yield b"x"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/storage/auth/token":
            return httpx.Response(200, json={"token": "tok-1"})
        return httpx.Response(200, content=body())

    with pytest.raises(fal_transport.FalTransportError) as err:
        fal_transport.read_private_output(
            creator, "https://v3.fal.media/files/abc/out.mp4", client=Recorder(handler).client
        )
    assert err.value.status_code is None and len(sent) < 20


def test_small_reads_give_up_quickly_and_a_paid_submit_does_not(creator) -> None:
    answer = {**SUBMIT_JSON, "status": "IN_QUEUE", "token": "tok-1"}
    rec = Recorder(lambda r: httpx.Response(200, json=answer))
    rec.client.timeout = fal_transport._TIMEOUT
    fal_transport.status(creator, SUBMIT_JSON["status_url"], client=rec.client)
    fal_transport.result(creator, SUBMIT_JSON["response_url"], client=rec.client)
    fal_transport.delete_fal_request_payloads(SUBMIT_JSON["request_id"], client=rec.client)
    fal_transport.read_private_output(
        creator, "https://v3.fal.media/files/abc/out.mp4", client=rec.client
    )
    fal_transport.submit(creator, "alibaba/happy-wan/prime/text-to-video", {}, client=rec.client)
    *reads, file, submit = [request.extensions["timeout"]["read"] for request in rec.requests]
    assert reads == [5.0, 5.0, 5.0, 5.0] and (file, submit) == (10.0, 30.0)


def test_a_paid_submit_is_never_retried(creator) -> None:
    rec = Recorder(lambda r: httpx.Response(503, text="try later"))
    with pytest.raises(fal_transport.FalTransportError) as err:
        fal_transport.submit(
            creator, "alibaba/happy-wan/prime/text-to-video", {}, client=rec.client
        )
    assert len(rec.requests) == 1
    assert err.value.request_may_have_been_accepted is True

    rec = Recorder(lambda r: httpx.Response(422, text="bad input"))
    with pytest.raises(fal_transport.FalTransportError) as err:
        fal_transport.submit(
            creator, "alibaba/happy-wan/prime/text-to-video", {}, client=rec.client
        )
    assert err.value.request_may_have_been_accepted is False


def test_a_timeout_after_sending_reports_an_unknown_outcome_without_leaking(creator) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout(f"timed out {request.url} {SECRET}")

    rec = Recorder(handler)
    with pytest.raises(fal_transport.FalTransportError) as err:
        fal_transport.submit(
            creator, "alibaba/happy-wan/prime/text-to-video", {}, client=rec.client
        )
    assert err.value.request_may_have_been_accepted is True
    assert SECRET not in str(err.value)
    assert len(rec.requests) == 1


def test_fal_error_bodies_stay_out_of_the_exception(creator) -> None:
    echoed = f"prompt: my private idea Key {SECRET} https://v3.fal.media/files/secret.mp4"
    rec = Recorder(lambda r: httpx.Response(422, text=echoed))
    with pytest.raises(fal_transport.FalTransportError) as err:
        fal_transport.result(creator, SUBMIT_JSON["response_url"], client=rec.client)
    assert str(err.value) == "fal returned HTTP 422"
    assert err.value.status_code == 422


def test_the_key_is_not_sent_to_a_foreign_host(creator) -> None:
    rec = Recorder(lambda r: httpx.Response(200, json={"status": "COMPLETED"}))
    for url in (
        "https://evil.example/status",
        "http://queue.fal.run/status",
        "https://fal.run.evil.test/x",
    ):
        with pytest.raises(fal_transport.FalTransportError):
            fal_transport.status(creator, url, client=rec.client)
        with pytest.raises(fal_transport.FalTransportError):
            fal_transport.read_private_output(creator, url, client=rec.client)
    assert rec.requests == []


def test_a_link_httpx_cannot_parse_is_refused_like_any_other(creator) -> None:
    rec = Recorder(lambda r: httpx.Response(200, json={}))
    for url in ("https://[fal.media/a.mp4", "https://fal.media:port/a.mp4", "https://\x00/a"):
        with pytest.raises(fal_transport.FalTransportError):
            fal_transport.read_private_output(creator, url, client=rec.client)
        with pytest.raises(fal_transport.FalTransportError):
            fal_transport.status(creator, url, client=rec.client)
    assert rec.requests == []


@pytest.mark.parametrize("upload_url", ["https://storage.example:port/put", "https://xn--/put"])
def test_a_bad_upload_link_from_fal_is_a_transport_error(creator, upload_url) -> None:
    body = {"upload_url": upload_url, "file_url": "https://v3.fal.media/files/a.mp4"}
    rec = Recorder(lambda r: httpx.Response(200, json=body))
    with pytest.raises(fal_transport.FalTransportError):
        fal_transport.upload_input(creator, "a.mp4", "video/mp4", b"x", client=rec.client)


def test_a_pre_signed_upload_link_never_reaches_the_log(creator, caplog) -> None:
    body = {
        "upload_url": "https://storage.example/put?signature=abc",
        "file_url": "https://v3.fal.media/files/a.mp4",
    }
    rec = Recorder(lambda r: httpx.Response(200, json=body))
    caplog.set_level(logging.INFO)
    fal_transport.upload_input(creator, "a.mp4", "video/mp4", b"x", client=rec.client)
    assert len(rec.requests) == 2
    assert "signature" not in caplog.text and "fal" not in caplog.text


def test_no_test_file_can_reach_fal_even_with_a_real_key_in_the_shell() -> None:
    """In a process of its own, with nothing but the suite's conftest between it and fal."""
    attempt = """
import uuid, httpx, tests.conftest
from app.config import settings
from app.models import User
from app.services import fal_transport as fal, generated_media_consent as consent
print("key", settings.fal_key.get_secret_value())
user = User(id=uuid.uuid4())
user.generated_media_consent_version = consent.GENERATED_MEDIA_CONSENT_VERSION
creator = consent.require_generated_media_consent(user)
for call in (
    lambda: fal.submit(creator, "alibaba/happy-wan/prime/text-to-video", {}),
    lambda: httpx.get("https://v3.fal.media/files/a.mp4"),
):
    try:
        call()
    except AssertionError as exc:
        print("refused", exc)
"""
    child = subprocess.run(
        [sys.executable, "-c", attempt],
        env={
            **os.environ,
            "FAL_KEY": "1b2c3d4e-0000-4000-8000-000000000000:not-a-real-key",
            # Should the guard be missing, the call dies here and not at fal.
            "HTTPS_PROXY": "http://127.0.0.1:9",
        },
        capture_output=True,
        text=True,
        timeout=120,
    )
    lines = child.stdout.splitlines()
    assert "key fake-fal-key" in lines, child.stderr
    assert len([line for line in lines if line.startswith("refused")]) == 2, child.stdout


def test_the_bare_cdn_domain_is_trusted_for_reads(creator) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/storage/auth/token":
            return httpx.Response(200, json={"token": "t"})
        return httpx.Response(200, content=b"v")

    rec = Recorder(handler)
    assert (
        fal_transport.read_private_output(
            creator, "https://fal.media/files/a.mp4", client=rec.client
        )
        == b"v"
    )


def test_a_foreign_status_url_in_the_submit_response_is_refused(creator) -> None:
    hostile = {**SUBMIT_JSON, "status_url": "https://evil.example/status"}
    rec = Recorder(lambda r: httpx.Response(200, json=hostile))
    with pytest.raises(fal_transport.FalTransportError):
        fal_transport.submit(
            creator, "alibaba/happy-wan/prime/text-to-video", {}, client=rec.client
        )


def test_status_reports_failures_and_cancel_maps_every_documented_code(creator) -> None:
    rec = Recorder(
        lambda r: httpx.Response(
            200, json={"status": "COMPLETED", "error": "boom", "error_type": "content_policy"}
        )
    )
    state = fal_transport.status(creator, SUBMIT_JSON["status_url"], client=rec.client)
    assert (state.state, state.error, state.error_type) == ("COMPLETED", "boom", "content_policy")

    for code, outcome in {
        200: "removed",
        202: "stop_requested",
        400: "already_completed",
        404: "not_found",
    }.items():
        rec = Recorder(lambda r, code=code: httpx.Response(code, json={}))
        assert (
            fal_transport.cancel(creator, SUBMIT_JSON["cancel_url"], client=rec.client) == outcome
        )
        assert rec.requests[0].method == "PUT"


def test_delete_payloads_targets_the_request_and_needs_no_creator() -> None:
    rec = Recorder(lambda r: httpx.Response(200, json={}))
    assert (
        fal_transport.delete_fal_request_payloads("req-0123456789", client=rec.client) == "deleted"
    )
    (request,) = rec.requests
    assert request.method == "DELETE"
    assert str(request.url) == "https://api.fal.ai/v1/models/requests/req-0123456789/payloads"
    # fal replays its answer to a repeated key for 10 minutes, and "still running" is an answer.
    assert "Idempotency-Key" not in request.headers
    with pytest.raises(ValueError):
        fal_transport.delete_fal_request_payloads("../../admin")


def test_a_missing_key_fails_before_any_request(creator, monkeypatch) -> None:
    monkeypatch.setattr(settings, "fal_key", SecretStr(""))
    rec = Recorder(lambda r: httpx.Response(200, json=SUBMIT_JSON))
    with pytest.raises(fal_transport.FalTransportError):
        fal_transport.submit(
            creator, "alibaba/happy-wan/prime/text-to-video", {}, client=rec.client
        )
    assert rec.requests == []


def test_every_public_entry_point_demands_a_consented_creator() -> None:
    public = {
        name: fn
        for name, fn in vars(fal_transport).items()
        if not name.startswith("_")
        and inspect.isfunction(fn)
        and fn.__module__ == fal_transport.__name__
    }
    assert set(public) == {
        "submit",
        "status",
        "result",
        "cancel",
        "upload_input",
        "read_private_output",
        "delete_fal_request_payloads",
    }
    for name, fn in public.items():
        if name == "delete_fal_request_payloads":
            continue
        first = next(iter(inspect.signature(fn).parameters.values()))
        assert first.name == "creator", name
        assert typing.get_type_hints(fn)["creator"] is ConsentedCreator, name


def test_calling_without_a_consented_creator_makes_no_request() -> None:
    rec = Recorder(lambda r: httpx.Response(200, json=SUBMIT_JSON))
    with pytest.raises(TypeError):
        fal_transport.submit(None, "alibaba/happy-wan/prime/text-to-video", {}, client=rec.client)
    with pytest.raises(TypeError):
        fal_transport.upload_input(uuid.uuid4(), "a.mp4", "video/mp4", b"", client=rec.client)
    assert rec.requests == []


def test_a_consented_creator_cannot_be_forged() -> None:
    with pytest.raises(TypeError):
        ConsentedCreator(uuid.uuid4(), GENERATED_MEDIA_CONSENT_VERSION, object())
