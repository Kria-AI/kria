"""One paid fal call that proves the output file is private (KRI-1837).

Runs the cheapest prompt-only job through app.services.fal_transport (no creator footage), then
checks that the output URL refuses an anonymous read and serves a read made with the storage
token. Prints HTTP status codes only, never the key or a signed URL. Each submit costs money, so
the request is written to .dev/fal-probe-state.json right after it is accepted. A rerun resumes
that request and never submits again; delete the file to pay for a fresh run.

    src/apps/api/.venv/bin/python scripts/dev/fal_privacy_probe.py

Reads FAL_KEY from the repo-root .env.
"""

from __future__ import annotations

import json
import os
import sys
import time
import uuid
from pathlib import Path
from urllib.parse import urlparse

REPO = Path(__file__).resolve().parents[2]
os.chdir(REPO)
sys.path.insert(0, str(REPO / "src" / "apps" / "api"))

import httpx  # noqa: E402

from app.models import User  # noqa: E402
from app.services import fal_transport  # noqa: E402
from app.services.generated_media_consent import (  # noqa: E402
    GENERATED_MEDIA_CONSENT_VERSION,
    require_generated_media_consent,
)

MODEL = "alibaba/happy-wan/prime/text-to-video"
PAYLOAD = {
    "prompt": "A slow still shot of a plain ceramic cup on a wooden table, soft daylight.",
    "resolution": "480p",
    "duration": 2,
    "audio": False,
    "aspect_ratio": "9:16",
    "enable_safety_checker": True,
}
STATE_FILE = REPO / ".dev" / "fal-probe-state.json"
POLL_SECONDS = 4
TIMEOUT_SECONDS = 600


def _code(exc: fal_transport.FalTransportError) -> str:
    return (
        str(exc.status_code) if exc.status_code is not None else f"no response ({exc})"
    )


def main() -> int:
    # The probe has no account. A transient user passes through the real gate, so the transport
    # still only sees a ConsentedCreator.
    probe_user = User(id=uuid.uuid4(), email="fal-probe@test.local")
    probe_user.generated_media_consent_version = GENERATED_MEDIA_CONSENT_VERSION
    creator = require_generated_media_consent(probe_user)

    if STATE_FILE.exists():
        state = json.loads(STATE_FILE.read_text())
        submission = fal_transport.FalSubmission(**state)
        print("resuming the saved request, no new submit")
    else:
        submission = fal_transport.submit(creator, MODEL, PAYLOAD)
        STATE_FILE.parent.mkdir(exist_ok=True)
        STATE_FILE.write_text(
            json.dumps(
                {
                    "request_id": submission.request_id,
                    "status_url": submission.status_url,
                    "response_url": submission.response_url,
                    "cancel_url": submission.cancel_url,
                }
            )
        )
        print("submit: accepted")

    deadline = time.monotonic() + TIMEOUT_SECONDS
    while True:
        try:
            state = fal_transport.status(creator, submission.status_url)
        except fal_transport.FalTransportError as exc:
            print(f"status check failed: HTTP {_code(exc)}")
            return 1
        if state.error:
            print(f"job failed: {state.error_type}")
            return 1
        if state.state == "COMPLETED":
            break
        if time.monotonic() > deadline:
            print(
                "timed out waiting for the job; the request is still saved for a resume"
            )
            return 1
        time.sleep(POLL_SECONDS)

    try:
        output_url = fal_transport.result(creator, submission.response_url)["video"][
            "url"
        ]
    except (fal_transport.FalTransportError, KeyError, TypeError) as exc:
        print(
            f"result fetch failed: {_code(exc) if isinstance(exc, fal_transport.FalTransportError) else 'no video.url'}"
        )
        return 1
    print(f"output host: {urlparse(output_url).hostname}")

    try:
        with httpx.stream(
            "GET", output_url, timeout=30, follow_redirects=False
        ) as anonymous:
            anonymous_status = anonymous.status_code
    except httpx.HTTPError as exc:
        print(f"(a) anonymous GET failed: {type(exc).__name__}")
        return 1
    print(f"(a) anonymous GET of output: {anonymous_status} (expect 403 or 404)")

    try:
        fal_transport.read_private_output(creator, output_url)
        token_status = "200"
    except fal_transport.FalTransportError as exc:
        token_status = _code(exc)
    print(f"(b) storage-token GET of output: {token_status} (expect 200)")

    try:
        delete_outcome = fal_transport.delete_fal_request_payloads(
            submission.request_id
        )
    except fal_transport.FalTransportError as exc:
        delete_outcome = f"HTTP {_code(exc)}"
    print(f"(c) delete request payloads: {delete_outcome}")

    private = anonymous_status in (403, 404) and token_status == "200"
    print(
        "RESULT: output URL is private"
        if private
        else "RESULT: output URL is NOT private"
    )
    return 0 if private else 1


if __name__ == "__main__":
    sys.exit(main())
