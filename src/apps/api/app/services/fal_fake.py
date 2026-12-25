"""A fake fal.ai server over `httpx.MockTransport` (KRI-1818). It answers; it never spends.

The real transport builds every request, so its host allowlist, headers and URLs stay under test.
"""

from __future__ import annotations

import json
import re
import subprocess
import tempfile
import uuid
from collections import Counter
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path

import httpx

FAKE_FAL_KEY = "fake-fal-key"


@lru_cache(maxsize=4)
def fake_instrumental(duration_s: int = 36, *, sample_rate: int = 44100, bpm: int = 120) -> bytes:
    """A click track at a known tempo, so measurement can be checked without a paid call."""
    period = 60.0 / bpm
    with tempfile.TemporaryDirectory(prefix="fake-fal-music-") as directory:
        path = Path(directory) / "instrumental.mp3"
        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                f"aevalsrc='0.8*sin(2*PI*880*t)*lt(mod(t\\,{period})\\,0.03)':s={sample_rate}:d={duration_s}",
                "-c:a",
                "libmp3lame",
                "-b:a",
                "192k",
                str(path),
            ],
            check=True,
            timeout=60,
        )
        return path.read_bytes()


@lru_cache(maxsize=4)
def fake_clip(duration_s: int = 3, *, audio: bool = False) -> bytes:
    """What Happy Wan Prime returns at 720p: 720x1280 at 24 fps, H.264, no audio."""
    sound = ("-f", "lavfi", "-i", f"sine=duration={duration_s}", "-c:a", "aac") if audio else ()
    with tempfile.TemporaryDirectory(prefix="fake-fal-") as directory:
        path = Path(directory) / "clip.mp4"
        subprocess.run(
            [
                *("ffmpeg", "-v", "error", "-f", "lavfi"),
                *("-i", f"testsrc2=size=720x1280:rate=24:duration={duration_s}"),
                *sound,
                *("-c:v", "libx264", "-preset", "fast", "-pix_fmt", "yuv420p"),
                # The index comes first, so a file cut short still opens.
                *("-movflags", "+faststart", str(path)),
            ],
            check=True,
            timeout=60,
        )
        return path.read_bytes()


def truncated_clip(clip: bytes) -> bytes:
    return clip[: len(clip) * 6 // 10]


class FakeFal:
    def __init__(self, media: bytes | None = None, *, polls_before_complete: int = 2) -> None:
        self._media = media
        self.polls_before_complete = polls_before_complete
        # accept, drop_response, garbled, foreign_url, unreachable or http_<code>
        self.submit_behaviour = "accept"
        # By kind (see `seen`): runs after fal acted on a call and before its answer lands.
        self.on_answer: dict[str, Callable[[], None]] = {}
        self.status_code = 200
        self.cancel_status = 200
        # One per cancel, before `cancel_status`: a code, or "lost" when fal removed the job and
        # its answer never arrived.
        self.cancel_answers: list[int | str] = []
        self.removed: set[str] = set()
        self.fail_with: str | None = None
        self.result_status = 200
        # Raw bytes instead of the normal result, and the file link inside the normal one.
        self.result_body: bytes | None = None
        self.file_url: str | None = None
        self.token_status = 200
        self.download_status = 200
        self.reported_size: int | None = None
        self.reported_duration_s: float | None = 3.0
        self.delete_statuses: list[int] = []
        self.requests: list[httpx.Request] = []
        self.submits: list[dict] = []
        self.request_ids: list[str] = []
        self._seen: Counter[str] = Counter()
        self._polls: Counter[str] = Counter()

    @property
    def media(self) -> bytes:
        return self._made("")

    @media.setter
    def media(self, value: bytes) -> None:
        self._media = value

    def _made(self, request_id: str) -> bytes:
        """The id says how long the clip is: on a dev stack another process may have submitted."""
        asked_music = re.search(r"fake-music-(\d+)s-", request_id)
        asked = re.search(r"fake-(\d+)s-", request_id)
        if self._media is not None:
            return self._media
        if asked_music:
            return fake_instrumental(int(asked_music[1]))
        return fake_clip(int(asked[1]) if asked else 3)

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self._answer))

    def seen(self, kind: str) -> int:
        """How many submit, status, result, cancel, token, download or delete calls it answered."""
        return self._seen[kind]

    def _answer(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        host, path = request.url.host, request.url.path
        if host == "queue.fal.run" and request.method == "POST":
            return self._count("submit", self._submit(request, path.strip("/")))
        if host == "queue.fal.run":
            request_id, _, action = path.partition("/requests/")[2].partition("/")
            if action == "status":
                return self._count("status", self._status(request_id))
            if action == "cancel":
                return self._cancel(request_id)
            return self._count("result", self._result(request_id))
        if path == "/storage/auth/token":
            return self._count(
                "token", httpx.Response(self.token_status, json={"token": "fake-token"})
            )
        if host == "v3.fal.media":
            content = self._made(path) if self.download_status == 200 else b""
            return self._count("download", httpx.Response(self.download_status, content=content))
        if host == "api.fal.ai" and request.method == "DELETE":
            code = self.delete_statuses.pop(0) if self.delete_statuses else 200
            return self._count("delete", httpx.Response(code, json={}))
        raise AssertionError(f"fake fal has no {request.method} {request.url}")

    def _count(self, kind: str, response: httpx.Response) -> httpx.Response:
        self._seen[kind] += 1
        self.on_answer.get(kind, lambda: None)()
        return response

    def _submit(self, request: httpx.Request, model: str) -> httpx.Response:
        if self.submit_behaviour == "unreachable":
            raise httpx.ConnectError("fake fal cannot be reached")
        self.submits.append({"model": model, "payload": json.loads(request.content)})
        code = self.submit_behaviour.removeprefix("http_")
        if code != self.submit_behaviour:
            return httpx.Response(int(code), json={"detail": "fake"})
        payload = self.submits[-1]["payload"]
        if "music_length_ms" in payload:
            seconds = max(1, int(round(int(payload["music_length_ms"]) / 1000)))
            request_id = f"fake-music-{seconds}s-{uuid.uuid4()}"
        else:
            request_id = f"fake-{payload['duration']}s-{uuid.uuid4()}"
        self.request_ids.append(request_id)
        if self.submit_behaviour == "drop_response":
            raise httpx.ReadTimeout("fake fal accepted the job and dropped its answer")
        if self.submit_behaviour == "garbled":
            return httpx.Response(200, content=b"<html>bad gateway</html>")
        app = "/".join(model.split("/")[:2])
        host = "evil.example" if self.submit_behaviour == "foreign_url" else "queue.fal.run"
        base = f"https://{host}/{app}/requests/{request_id}"
        return httpx.Response(
            200,
            json={
                "request_id": request_id,
                "response_url": base,
                "status_url": f"{base}/status",
                "cancel_url": f"{base}/cancel",
            },
        )

    def _cancel(self, request_id: str) -> httpx.Response:
        answer = self.cancel_answers.pop(0) if self.cancel_answers else self.cancel_status
        if request_id in self.removed:
            answer = 404
        if answer in (200, "lost"):
            self.removed.add(request_id)
        response = self._count("cancel", httpx.Response(200 if answer == "lost" else answer))
        if answer == "lost":
            raise httpx.ReadTimeout("fake fal removed the job and dropped its answer")
        return response

    def _status(self, request_id: str) -> httpx.Response:
        if request_id in self.removed:
            return httpx.Response(404, json={})
        if self.status_code != 200:
            return httpx.Response(self.status_code, json={})
        self._polls[request_id] += 1
        if self._polls[request_id] <= self.polls_before_complete:
            waiting = "IN_QUEUE" if self._polls[request_id] == 1 else "IN_PROGRESS"
            return httpx.Response(202, json={"status": waiting})
        failure = {"error": "fake failure", "error_type": self.fail_with} if self.fail_with else {}
        return httpx.Response(200, json={"status": "COMPLETED", **failure})

    def _result(self, request_id: str) -> httpx.Response:
        if self.result_status != 200:
            return httpx.Response(self.result_status, json={})
        if self.result_body is not None:
            return httpx.Response(200, content=self.result_body)
        size = len(self._made(request_id)) if self.reported_size is None else self.reported_size
        if "fake-music-" in request_id:
            asked = re.search(r"fake-music-(\d+)s-", request_id)
            duration = float(asked[1]) if asked else 36.0
            return httpx.Response(
                200,
                json={
                    "audio": {
                        "url": self.file_url
                        or f"https://v3.fal.media/files/{request_id}/output.mp3",
                        "content_type": "audio/mpeg",
                        "file_name": "music_generated.mp3",
                        "file_size": size,
                    },
                    "duration": duration,
                },
            )
        return httpx.Response(
            200,
            json={
                "video": {
                    "url": self.file_url or f"https://v3.fal.media/files/{request_id}/output.mp4",
                    "content_type": "video/mp4",
                    "file_size": size,
                    "width": 720,
                    "height": 1280,
                    "fps": 24,
                    "duration": self.reported_duration_s,
                },
                "duration": self.reported_duration_s,
            },
        )


@lru_cache(maxsize=1)
def dev_fake() -> FakeFal:
    return FakeFal()
