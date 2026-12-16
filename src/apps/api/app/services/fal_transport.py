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
import re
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

_API_HOST_SUFFIXES = (".fal.run", ".fal.ai")
_CDN_HOST_SUFFIXES = (".fal.media", ".fal.ai", ".fal.run")
_MODEL_ID = re.compile(r"^[a-z0-9][a-z0-9_.-]*(/[a-z0-9][a-z0-9_.-]*)+$")
_REQUEST_ID = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
_TIMEOUT = httpx.Timeout(30.0, connect=10.0)
_ERROR_BODY_LIMIT = 300

__all__ = [
    "FalStatus",
    "FalSubmission",
    "FalTransportError",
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
        request_may_have_been_accepted: bool = False,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.request_may_have_been_accepted = request_may_have_been_accepted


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


def _trusted_url(url: str, suffixes: tuple[str, ...]) -> str:
    """The key only goes to fal hosts, whatever URL fal or a caller hands us."""
    parsed = urlparse(url)
    host = parsed.hostname or ""
    if parsed.scheme != "https" or not host.endswith(suffixes):
        raise FalTransportError("refusing to send fal credentials to an untrusted URL")
    return url


def _status_error(response: httpx.Response, *, submit: bool = False) -> FalTransportError:
    body = _redact(response.text[:_ERROR_BODY_LIMIT])
    return FalTransportError(
        f"fal returned HTTP {response.status_code}: {body}",
        status_code=response.status_code,
        request_may_have_been_accepted=submit and response.status_code >= 500,
    )


def _send(
    client: httpx.Client | None,
    method: str,
    url: str,
    *,
    submit: bool = False,
    **kwargs: Any,
) -> httpx.Response:
    owned = client is None
    http = client or httpx.Client(timeout=_TIMEOUT, follow_redirects=False)
    try:
        return http.request(method, url, **kwargs)
    except httpx.HTTPError as exc:
        # Type name only: httpx messages can carry the URL, which may be a signed one.
        before_send = isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout))
        raise FalTransportError(
            f"fal request failed: {type(exc).__name__}",
            request_may_have_been_accepted=submit and not before_send,
        ) from None
    finally:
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
        headers={**_auth(), **_privacy_headers()},
        json=payload,
    )
    if response.status_code not in (200, 201):
        raise _status_error(response, submit=True)
    data = _json_object(response)
    try:
        submission = FalSubmission(
            request_id=str(data["request_id"]),
            status_url=_trusted_url(str(data["status_url"]), _API_HOST_SUFFIXES),
            response_url=_trusted_url(str(data["response_url"]), _API_HOST_SUFFIXES),
            cancel_url=_trusted_url(str(data["cancel_url"]), _API_HOST_SUFFIXES),
        )
    except KeyError:
        # The request is queued and billable even though we cannot track it.
        raise FalTransportError(
            "fal submit response is missing queue fields",
            status_code=response.status_code,
            request_may_have_been_accepted=True,
        ) from None
    logger.info("fal_submitted", request_id=submission.request_id, model_id=model_id)
    return submission


def status(
    creator: ConsentedCreator, status_url: str, *, client: httpx.Client | None = None
) -> FalStatus:
    _require_creator(creator)
    response = _send(client, "GET", _trusted_url(status_url, _API_HOST_SUFFIXES), headers=_auth())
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
    response = _send(client, "GET", _trusted_url(response_url, _API_HOST_SUFFIXES), headers=_auth())
    if response.status_code != 200:
        raise _status_error(response)
    return _json_object(response)


def cancel(
    creator: ConsentedCreator, cancel_url: str, *, client: httpx.Client | None = None
) -> Literal["removed", "stop_requested", "already_completed", "not_found"]:
    _require_creator(creator)
    response = _send(client, "PUT", _trusted_url(cancel_url, _API_HOST_SUFFIXES), headers=_auth())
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
        upload_url, file_url = str(body["upload_url"]), str(body["file_url"])
    except KeyError:
        raise FalTransportError("fal upload response is missing urls") from None
    if urlparse(upload_url).scheme != "https":
        raise FalTransportError("fal returned a non-https upload URL")
    # The upload URL is pre-signed, so the fal key is deliberately not sent to it.
    put = _send(client, "PUT", upload_url, headers={"Content-Type": content_type}, content=data)
    if not 200 <= put.status_code < 300:
        raise _status_error(put)
    return UploadedInput(file_url=file_url)


def read_private_output(
    creator: ConsentedCreator, url: str, *, client: httpx.Client | None = None
) -> bytes:
    """Download an output file whose ACL forbids anonymous reads, using a storage token."""
    _require_creator(creator)
    _trusted_url(url, _CDN_HOST_SUFFIXES)
    token_response = _send(
        client,
        "POST",
        f"{REST_BASE}/storage/auth/token?storage_type={STORAGE_TYPE}",
        headers=_auth(),
        json={},
    )
    if token_response.status_code != 200:
        raise _status_error(token_response)
    token_body = _json_object(token_response)
    token = token_body.get("token")
    if not isinstance(token, str) or not token:
        raise FalTransportError("fal storage token response has no token")
    scheme = str(token_body.get("token_type") or "Bearer")
    fetched = _send(client, "GET", url, headers={"Authorization": f"{scheme} {token}"})
    if fetched.status_code != 200:
        raise _status_error(fetched)
    return fetched.content


def delete_fal_request_payloads(
    request_id: str, *, client: httpx.Client | None = None
) -> Literal["deleted", "not_found"]:
    """Erase fal's stored payloads and output files for one request.

    Takes no creator on purpose: account erasure must be able to call it after consent is gone.
    It sends no creator data. KRI-1818 owns recording request ids and calling this from the
    erasure sweep. fal answers 400 while the request is still running.
    """
    if not _REQUEST_ID.match(request_id):
        raise ValueError("request_id is not a fal request id")
    response = _send(
        client,
        "DELETE",
        f"{API_BASE}/v1/models/requests/{request_id}/payloads",
        headers={**_auth(), "Idempotency-Key": f"kria-delete-{request_id}"},
    )
    if response.status_code in (200, 202, 204):
        return "deleted"
    if response.status_code == 404:
        return "not_found"
    raise _status_error(response)
