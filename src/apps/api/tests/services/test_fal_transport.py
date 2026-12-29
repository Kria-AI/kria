"""fal transport behaviour, replayed over httpx.MockTransport (KRI-1837)."""

from __future__ import annotations

import http.client
import inspect
import json
import logging
import os
import socket
import ssl
import subprocess
import sys
import threading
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
        if request.url.host == "api.fal.ai":
            link = f"{request.url.params['url']}?identity=abc"
            return httpx.Response(200, json={"signed_url": link})
        return httpx.Response(200)

    rec = Recorder(handler)
    uploaded = fal_transport.upload_input(
        creator, "clip.mp4", "video/mp4", b"bytes", client=rec.client
    )
    initiate, put, sign = rec.requests
    assert initiate.url.path == "/storage/upload/initiate"
    assert initiate.url.params["storage_type"] == "fal-cdn-v3"
    assert json.loads(initiate.content) == {"file_name": "clip.mp4", "content_type": "video/mp4"}
    _assert_privacy_headers(initiate)
    assert put.method == "PUT" and put.content == b"bytes"
    assert "Authorization" not in put.headers
    # A private upload opens for the model only by a signed link, for as long as the file exists.
    assert (sign.method, sign.url.path) == ("POST", "/v1/storage/files/sign")
    assert dict(sign.url.params) == {"url": "https://v3.fal.media/files/abc/clip.mp4"}
    assert json.loads(sign.content) == {"expiration_seconds": 1800}
    assert uploaded.file_url == "https://v3.fal.media/files/abc/clip.mp4?identity=abc"


@pytest.mark.parametrize(
    "answer",
    [
        (403, {}),
        (200, {}),
        (200, {"signed_url": "https://v3.fal.media/files/a.mp4"}),
        (200, {"signed_url": "https://evil.example/files/a.mp4?identity=abc"}),
    ],
)
def test_an_upload_without_a_signed_link_fails(creator, answer) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.fal.ai":
            return httpx.Response(answer[0], json=answer[1])
        link = "https://v3.fal.media/files/a.mp4"
        return httpx.Response(200, json={"upload_url": f"{link}?sig=1", "file_url": link})

    with pytest.raises(fal_transport.FalTransportError):
        fal_transport.upload_input(
            creator, "a.mp4", "video/mp4", b"x", client=Recorder(handler).client
        )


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


class SlowFal:
    """A real TLS server on this machine. It sends ``quick`` answers at once, and every other answer
    a piece at a time for 5 s: from its first header on, or from its body on. Or it takes a second
    to accept a connection."""

    def __init__(self, tls: ssl.SSLContext, quick: dict[str, dict], starting_with: str) -> None:
        self._tls, self.quick, self.starting_with = tls, quick, starting_with
        self.cut, self.asked = threading.Event(), []
        self._listening = socket.create_server(("127.0.0.1", 0))
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self) -> None:
        while True:
            try:
                connection, _ = self._listening.accept()
            except OSError:
                return
            threading.Thread(target=self._answer, args=(connection,), daemon=True).start()

    def _answer(self, connection: socket.socket) -> None:
        if self.starting_with == "its handshake":
            time.sleep(1)
        try:
            secure = self._tls.wrap_socket(connection, server_side=True)
            with secure as peer, peer.makefile("rb") as request:
                first_line = request.readline()
                if not first_line:
                    self.cut.set()
                    return
                # All of it: Linux resets a connection that is closed with something unread.
                headers = http.client.parse_headers(request)
                request.read(int(headers.get("Content-Length", 0)))
                self._send(peer, first_line.split()[1].decode().partition("?")[0])
        except OSError:
            self.cut.set()

    def _send(self, peer: ssl.SSLSocket, path: str) -> None:
        self.asked.append(path)
        start = b"HTTP/1.1 200 OK\r\nConnection: close\r\n"
        if path in self.quick:
            body = json.dumps(self.quick[path]).encode()
            peer.sendall(start + b"Content-Length: %d\r\n\r\n" % len(body) + body)
            return
        peer.sendall(start)
        if self.starting_with == "its body":
            peer.sendall(b"Content-Length: 1000000\r\n\r\n")
        for _ in range(100):
            peer.sendall(b"X-More: y\r\n")
            time.sleep(0.05)

    def client(self) -> httpx.Client:
        port = self._listening.getsockname()[1]

        class Here(httpx.HTTPTransport):
            def handle_request(self, request: httpx.Request) -> httpx.Response:
                path = request.url.raw_path.decode()
                request.url = httpx.URL(f"https://127.0.0.1:{port}{path}")
                return super().handle_request(request)

        return httpx.Client(transport=Here(verify=False), timeout=fal_transport._TIMEOUT)

    def close(self) -> None:
        self._listening.close()


@pytest.fixture(scope="module")
def tls(tmp_path_factory) -> ssl.SSLContext:
    folder = tmp_path_factory.mktemp("tls")
    key, cert = str(folder / "key.pem"), str(folder / "cert.pem")
    command = ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1"]
    command += ["-subj", "/CN=localhost", "-keyout", key, "-out", cert]
    subprocess.run(command, check=True, capture_output=True)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    return context


FILE = "https://v3.fal.media/files/abc/out.mp4"
# The limit that must end each call, what it gets at once before that, and the call.
CALLS = {
    "submit": ("SUBMIT", {}, lambda by: fal_transport.submit(by, "alibaba/happy-wan", {})),
    "status": ("ANSWER", {}, lambda by: fal_transport.status(by, SUBMIT_JSON["status_url"])),
    "result": ("ANSWER", {}, lambda by: fal_transport.result(by, SUBMIT_JSON["response_url"])),
    "cancel": ("ANSWER", {}, lambda by: fal_transport.cancel(by, SUBMIT_JSON["cancel_url"])),
    "token": ("ANSWER", {}, lambda by: fal_transport.read_private_output(by, FILE)),
    "file": (
        "DOWNLOAD",
        {"/storage/auth/token": {"token": "tok-1"}},
        lambda by: fal_transport.read_private_output(by, FILE, max_bytes=10**6),
    ),
    "erase": (
        "ANSWER",
        {},
        lambda by: fal_transport.delete_fal_request_payloads("req-0123456789"),
    ),
    "upload link": (
        "ANSWER",
        {},
        lambda by: fal_transport.upload_input(by, "a", "video/mp4", b"x"),
    ),
    "upload": (
        "UPLOAD",
        {"/storage/upload/initiate": {"upload_url": "https://a.example/put", "file_url": FILE}},
        lambda by: fal_transport.upload_input(by, "a", "video/mp4", b"x"),
    ),
}


@pytest.mark.parametrize("starting_with", ["its headers", "its body"])
@pytest.mark.parametrize("call", CALLS)
def test_an_answer_that_never_ends_is_cut_off(creator, monkeypatch, tls, call, starting_with):
    """Each read is quick, so httpx alone would wait for the end. Giving up has to close the
    connection too, or every try would leave one open."""
    limit, quick, ask = CALLS[call]
    monkeypatch.setattr(fal_transport, f"{limit}_DEADLINE_S", 0.5)
    fal = SlowFal(tls, quick, starting_with)
    monkeypatch.setattr(fal_transport, "_http_client", fal.client)
    started = time.monotonic()
    with pytest.raises(fal_transport.FalTransportError) as err:
        ask(creator)
    took = time.monotonic() - started
    cut = fal.cut.wait(timeout=2)
    fal.close()
    assert str(err.value) == "fal request failed: no whole answer in time"
    assert took < 4 and cut
    assert err.value.status_code is None and err.value.timed_out
    assert err.value.request_may_have_been_accepted is (call == "submit")
    for thread in threading.enumerate():
        if thread.name == "fal-call":
            thread.join(timeout=2)
            assert not thread.is_alive()


def test_a_submit_given_up_while_it_connects_is_never_sent(creator, monkeypatch, tls):
    """Nobody waits for its answer any more, so it would be a paid job without an id."""
    monkeypatch.setattr(fal_transport, "SUBMIT_DEADLINE_S", 0.5)
    fal = SlowFal(tls, {}, "its handshake")
    monkeypatch.setattr(fal_transport, "_http_client", fal.client)
    with pytest.raises(fal_transport.FalTransportError) as err:
        fal_transport.submit(creator, "alibaba/happy-wan", {})
    cut = fal.cut.wait(timeout=4)
    fal.close()
    assert fal.asked == []
    assert cut
    assert err.value.timed_out and err.value.request_may_have_been_accepted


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
        "signed_url": "https://v3.fal.media/files/a.mp4?signature=abc",
    }
    rec = Recorder(lambda r: httpx.Response(200, json=body))
    caplog.set_level(logging.INFO)
    fal_transport.upload_input(creator, "a.mp4", "video/mp4", b"x", client=rec.client)
    assert len(rec.requests) == 3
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
    # fal caches its answer to a key for 10 minutes, maybe also "still running".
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
