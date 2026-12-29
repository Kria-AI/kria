"""Plain-HTTP fal.ai client with the privacy settings fixed in code (KRI-1837).

No fal SDK: the SDK would let a call site forget the privacy headers. Every public function except
`delete_fal_request_payloads` needs a `ConsentedCreator`, so a fal call cannot be made for a
creator who has not accepted the generated-media notice. Facts and sources:
docs/pipelines/generated-media-fal.md.

Scope is transport only. Job state, budgets and retries belong to KRI-1818. A paid submit is
never retried here: `FalTransportError.request_may_have_been_accepted` tells the caller when the
outcome is unknown.
"""

from __future__ import annotations

import json
import logging
import re
import socket
import threading
from concurrent.futures import Future
from contextlib import suppress
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import urlparse

import httpx
import structlog

from app.config import settings
from app.services.generated_media_consent import ConsentedCreator

logger = structlog.get_logger()

QUEUE_BASE = "https://queue.fal.run"
REST_BASE = "https://rest.fal.ai"
API_BASE = "https://api.fal.ai"
STORAGE_TYPE = "fal-cdn-v3"

_API_DOMAINS = ("fal.run", "fal.ai")
_CDN_DOMAINS = ("fal.media", "fal.ai", "fal.run")
_MODEL_ID = re.compile(r"^[a-z0-9][a-z0-9_.-]*(/[a-z0-9][a-z0-9_.-]*)+$")
_REQUEST_ID = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
_TIMEOUT = httpx.Timeout(30.0, connect=10.0)
# Small reads that are asked again. They run on `light`, whose two slots also answer chat turns.
_READ_TIMEOUT = httpx.Timeout(5.0)
_DOWNLOAD_TIMEOUT = httpx.Timeout(10.0)
# For a whole call, from the DNS lookup to the last byte. httpx limits each read, so an answer sent
# a byte at a time has no limit of its own.
ANSWER_DEADLINE_S = 10.0
DOWNLOAD_DEADLINE_S = 45.0  # a file that takes 2 s once took 305 s
SUBMIT_DEADLINE_S = 60.0  # giving up on an answer that still comes loses a paid job
UPLOAD_DEADLINE_S = 300.0
# Only these prove that fal did not queue a submit. Any other answer may hide a paid job.
_SUBMIT_REFUSED = frozenset({400, 401, 403, 404, 422, 429})

# httpx logs every URL at INFO, the level our workers run at. Output links and pre-signed upload
# links open private media, and an upload link can be on any host.
_calling_fal: ContextVar[bool] = ContextVar("calling_fal", default=False)
logging.getLogger("httpx").addFilter(lambda _record: not _calling_fal.get())

__all__ = [
    "FalOutputTooLarge",
    "FalStatus",
    "FalSubmission",
    "FalTransportError",
    "UntrustedUrl",
    "UploadedInput",
    "cancel",
    "delete_fal_request_payloads",
    "read_private_output",
    "result",
    "status",
    "submit",
    "upload_input",
]


class FalTransportError(Exception):
    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        timed_out: bool = False,
        request_may_have_been_accepted: bool = False,
        unbilled: bool = False,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.timed_out = timed_out
        self.request_may_have_been_accepted = request_may_have_been_accepted
        self.unbilled = unbilled  # fal says that this answer costs nothing


class UntrustedUrl(FalTransportError):
    """Not a link we open, whoever asks."""


class FalOutputTooLarge(Exception):
    """The output file is larger than the caller accepts."""


@dataclass(frozen=True, slots=True)
class FalSubmission:
    request_id: str
    status_url: str
    response_url: str
    cancel_url: str


@dataclass(frozen=True, slots=True)
class FalStatus:
    state: str
    error: str | None
    error_type: str | None


@dataclass(frozen=True, slots=True)
class UploadedInput:
    file_url: str


def _key() -> str:
    key = settings.fal_key.get_secret_value()
    if not key:
        raise FalTransportError("FAL_KEY is not configured")
    return key


def _redact(text: str) -> str:
    key = settings.fal_key.get_secret_value()
    if key:
        text = text.replace(key, "[redacted]")
    return re.sub(r"(?i)\b(key|bearer)\s+[A-Za-z0-9._:~+/=-]{8,}", r"\1 [redacted]", text)


def _auth() -> dict[str, str]:
    return {"Authorization": f"Key {_key()}"}


def _privacy_headers() -> dict[str, str]:
    lifecycle = {
        "expiration_duration_seconds": settings.fal_output_expiry_seconds,
        "initial_acl": {"default": "forbid"},
    }
    return {
        "X-Fal-Store-IO": "0",
        "X-Fal-Object-Lifecycle-Preference": json.dumps(lifecycle, separators=(",", ":")),
    }


def _require_creator(creator: object) -> None:
    if not isinstance(creator, ConsentedCreator):
        raise TypeError("fal calls need a ConsentedCreator from require_generated_media_consent")


def _trusted_url(url: str, domains: tuple[str, ...]) -> str:
    """The key only goes to fal hosts, whatever URL fal or a caller hands us."""
    try:
        parsed = urlparse(url)
        host = parsed.hostname or ""
        sent_to = httpx.URL(url).host
    except (httpx.InvalidURL, ValueError):
        host = sent_to = ""
    if (
        not host
        or host != sent_to
        or parsed.scheme != "https"
        or not any(host == d or host.endswith(f".{d}") for d in domains)
    ):
        raise UntrustedUrl("refusing to send fal credentials to an untrusted URL")
    return url


def _status_error(response: httpx.Response, *, submit: bool = False) -> FalTransportError:
    # The body stays out of the message: fal 422s echo the prompt and input file URLs.
    return FalTransportError(
        f"fal returned HTTP {response.status_code}",
        status_code=response.status_code,
        request_may_have_been_accepted=submit and response.status_code not in _SUBMIT_REFUSED,
        unbilled=_no_units(response),
    )


def _no_units(response: httpx.Response) -> bool:
    try:
        return float(response.headers["x-fal-billable-units"]) == 0
    except (KeyError, ValueError):
        return False


def _http_client() -> httpx.Client:
    if settings.fal_fake_transport:
        from app.services.fal_fake import dev_fake  # noqa: PLC0415

        return dev_fake().client()
    return httpx.Client(timeout=_TIMEOUT, follow_redirects=False)


def _send(
    client: httpx.Client | None,
    method: str,
    url: str,
    *,
    deadline_s: float | None = None,
    submit: bool = False,
    **kwargs: Any,
) -> httpx.Response:
    """One call with one limit for all of it.

    It has a thread of its own, so that nothing it waits for can hold the caller longer. When the
    time is up its connection is shut, which ends a read that waits, and with it the thread.
    """
    answer: Future[httpx.Response] = Future()
    given_up = threading.Event()
    sockets: list[socket.socket] = []

    def trace(event: str, info: dict[str, Any]) -> None:
        if event in ("connection.connect_tcp.complete", "connection.start_tls.complete"):
            stream = info["return_value"]
            sockets.append(stream.get_extra_info("socket"))
            if given_up.is_set():
                stream.close()  # or a submit that nobody waits for would still be sent

    def ask() -> None:
        try:
            answer.set_result(
                _request(client, method, url, submit=submit, extensions={"trace": trace}, **kwargs)
            )
        except BaseException as exc:  # noqa: BLE001 - raised again by `answer.result()`
            answer.set_exception(exc)

    threading.Thread(target=ask, name="fal-call", daemon=True).start()
    try:
        return answer.result(timeout=deadline_s or ANSWER_DEADLINE_S)
    except TimeoutError:
        raise FalTransportError(
            "fal request failed: no whole answer in time",
            timed_out=True,
            request_may_have_been_accepted=submit,
        ) from None
    finally:
        given_up.set()
        if not answer.done():
            for connection in sockets:
                # Not `SSLSocket.shutdown`, which would take the TLS state from under the read.
                # The plain socket was given to TLS and refuses.
                with suppress(OSError):
                    socket.socket.shutdown(connection, socket.SHUT_RDWR)


def _request(
    client: httpx.Client | None,
    method: str,
    url: str,
    *,
    submit: bool,
    max_bytes: int | None = None,
    **kwargs: Any,
) -> httpx.Response:
    owned = client is None
    http = client or _http_client()
    quiet = _calling_fal.set(True)
    try:
        if max_bytes is None:
            return http.request(method, url, **kwargs)
        with http.stream(method, url, **kwargs) as response:
            body = bytearray()
            for chunk in response.iter_bytes():
                body += chunk
                if len(body) > max_bytes:
                    raise FalOutputTooLarge(f"fal output is larger than {max_bytes} bytes")
            return httpx.Response(response.status_code, content=bytes(body))
    except (httpx.HTTPError, httpx.InvalidURL, UnicodeError) as exc:
        # Type name only: httpx messages can carry the URL, which may be a signed one.
        before_send = isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout))
        raise FalTransportError(
            f"fal request failed: {type(exc).__name__}",
            timed_out=isinstance(exc, httpx.TimeoutException),
            request_may_have_been_accepted=submit and not before_send,
        ) from None
    finally:
        _calling_fal.reset(quiet)
        if owned:
            http.close()


def _json_object(response: httpx.Response) -> dict[str, Any]:
    try:
        data = response.json()
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise FalTransportError("fal returned a non-object body", status_code=response.status_code)
    return data


def submit(
    creator: ConsentedCreator,
    model_id: str,
    payload: dict[str, Any],
    *,
    client: httpx.Client | None = None,
) -> FalSubmission:
    _require_creator(creator)
    if not _MODEL_ID.match(model_id):
        raise ValueError("model_id must look like owner/app[/path]")
    response = _send(
        client,
        "POST",
        f"{QUEUE_BASE}/{model_id}",
        submit=True,
        deadline_s=SUBMIT_DEADLINE_S,
        # fal re-queues a job up to 10 times after a runner error unless told not to.
        headers={**_auth(), **_privacy_headers(), "X-Fal-No-Retry": "1"},
        json=payload,
    )
    if response.status_code not in (200, 201):
        raise _status_error(response, submit=True)
    try:
        data = _json_object(response)
        submission = FalSubmission(
            request_id=str(data["request_id"]),
            status_url=_trusted_url(str(data["status_url"]), _API_DOMAINS),
            response_url=_trusted_url(str(data["response_url"]), _API_DOMAINS),
            cancel_url=_trusted_url(str(data["cancel_url"]), _API_DOMAINS),
        )
        if not _REQUEST_ID.match(submission.request_id):
            raise FalTransportError("fal returned an unusable request id")
    except (KeyError, FalTransportError):
        # The request is queued and billable even though we cannot track it.
        raise FalTransportError(
            "fal accepted the submit but its response is unusable",
            status_code=response.status_code,
            request_may_have_been_accepted=True,
        ) from None
    logger.info("fal_submitted", request_id=submission.request_id, model_id=model_id)
    return submission


def status(
    creator: ConsentedCreator, status_url: str, *, client: httpx.Client | None = None
) -> FalStatus:
    _require_creator(creator)
    url = _trusted_url(status_url, _API_DOMAINS)
    response = _send(client, "GET", url, headers=_auth(), timeout=_READ_TIMEOUT)
    if response.status_code not in (200, 202):
        raise _status_error(response)
    data = _json_object(response)
    error = data.get("error")
    error_type = data.get("error_type")
    return FalStatus(
        state=str(data.get("status", "")),
        error=_redact(str(error)) if error else None,
        error_type=str(error_type) if error_type else None,
    )


def result(
    creator: ConsentedCreator, response_url: str, *, client: httpx.Client | None = None
) -> dict[str, Any]:
    _require_creator(creator)
    url = _trusted_url(response_url, _API_DOMAINS)
    response = _send(client, "GET", url, headers=_auth(), timeout=_READ_TIMEOUT)
    if response.status_code != 200:
        raise _status_error(response)
    return _json_object(response)


def cancel(
    creator: ConsentedCreator, cancel_url: str, *, client: httpx.Client | None = None
) -> Literal["removed", "stop_requested", "already_completed", "not_found"]:
    _require_creator(creator)
    url = _trusted_url(cancel_url, _API_DOMAINS)
    response = _send(client, "PUT", url, headers=_auth(), timeout=ANSWER_DEADLINE_S)
    outcomes = {
        200: "removed",
        202: "stop_requested",
        400: "already_completed",
        404: "not_found",
    }
    if response.status_code not in outcomes:
        raise _status_error(response)
    return outcomes[response.status_code]  # type: ignore[return-value]


def upload_input(
    creator: ConsentedCreator,
    file_name: str,
    content_type: str,
    data: bytes,
    *,
    deadline_s: float | None = None,
    client: httpx.Client | None = None,
) -> UploadedInput:
    _require_creator(creator)
    initiate = _send(
        client,
        "POST",
        f"{REST_BASE}/storage/upload/initiate?storage_type={STORAGE_TYPE}",
        headers={**_auth(), **_privacy_headers()},
        json={"file_name": file_name, "content_type": content_type},
    )
    if initiate.status_code != 200:
        raise _status_error(initiate)
    body = _json_object(initiate)
    try:
        upload_url = str(body["upload_url"])
        file_url = _trusted_url(str(body["file_url"]), _CDN_DOMAINS)
    except KeyError:
        raise FalTransportError("fal upload response is missing urls") from None
    if urlparse(upload_url).scheme != "https":
        raise FalTransportError("fal returned a non-https upload URL")
    # The upload URL is pre-signed, so the fal key is deliberately not sent to it.
    put = _send(
        client,
        "PUT",
        upload_url,
        deadline_s=deadline_s or UPLOAD_DEADLINE_S,
        headers={"Content-Type": content_type},
        content=data,
    )
    if not 200 <= put.status_code < 300:
        raise _status_error(put)
    return UploadedInput(file_url=_signed(file_url, client))


def _signed(file_url: str, client: httpx.Client | None) -> str:
    """A link to one private upload that opens without our key, until the upload itself expires.
    The model's own servers read it, and they are refused at the plain link."""
    response = _send(
        client,
        "POST",
        f"{API_BASE}/v1/storage/files/sign",
        params={"url": file_url},
        headers=_auth(),
        json={"expiration_seconds": settings.fal_output_expiry_seconds},
    )
    if response.status_code != 200:
        raise _status_error(response)
    link = _json_object(response).get("signed_url")
    if not isinstance(link, str) or link == file_url:
        raise FalTransportError("fal returned no signed link")
    return _trusted_url(link, _CDN_DOMAINS)


def read_private_output(
    creator: ConsentedCreator,
    url: str,
    *,
    client: httpx.Client | None = None,
    max_bytes: int | None = None,
) -> bytes:
    """Download an output file whose ACL forbids anonymous reads, using a storage token.

    A refused token request carries no `status_code`, so a bad key never reads as an expired file.
    """
    _require_creator(creator)
    _trusted_url(url, _CDN_DOMAINS)
    token_response = _send(
        client,
        "POST",
        f"{REST_BASE}/storage/auth/token?storage_type={STORAGE_TYPE}",
        headers=_auth(),
        json={},
        timeout=_READ_TIMEOUT,
    )
    if token_response.status_code != 200:
        raise FalTransportError(f"fal storage token returned HTTP {token_response.status_code}")
    token_body = _json_object(token_response)
    token = token_body.get("token")
    if not isinstance(token, str) or not token:
        raise FalTransportError("fal storage token response has no token")
    scheme = str(token_body.get("token_type") or "Bearer")
    fetched = _send(
        client,
        "GET",
        url,
        deadline_s=DOWNLOAD_DEADLINE_S,
        max_bytes=max_bytes,
        headers={"Authorization": f"{scheme} {token}"},
        timeout=_DOWNLOAD_TIMEOUT,
    )
    if fetched.status_code != 200:
        raise _status_error(fetched)
    return fetched.content


def delete_fal_request_payloads(
    request_id: str, *, client: httpx.Client | None = None
) -> Literal["deleted", "not_found"]:
    """Erase fal's stored payloads and output files for one request.

    Takes no creator on purpose: account erasure must be able to call it after consent is gone.
    It sends no creator data. fal answers 400 while the request is still running.
    """
    if not _REQUEST_ID.match(request_id):
        raise ValueError("request_id is not a fal request id")
    response = _send(
        client,
        "DELETE",
        f"{API_BASE}/v1/models/requests/{request_id}/payloads",
        # No Idempotency-Key: fal caches its answer to one for 10 minutes, and does not say that a
        # 400 ("still running") is left out. Asking twice is harmless.
        headers=_auth(),
        timeout=_READ_TIMEOUT,
    )
    if response.status_code in (200, 202, 204):
        return "deleted"
    if response.status_code == 404:
        return "not_found"
    raise _status_error(response)
