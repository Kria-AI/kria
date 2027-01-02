"""A fake fal.ai server over `httpx.MockTransport` (KRI-1818). It answers; it never spends.

The real transport builds every request, so its host allowlist, headers and URLs stay under test.
"""

from __future__ import annotations

import io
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
from PIL import Image, ImageOps

FAKE_FAL_KEY = "fake-fal-key"
_SIGNATURE = "identity=fake-signature"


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


def fake_two_frame_clip(start: bytes, end: bytes, duration_s: int, size: tuple[int, int]) -> bytes:
    """A crossfade whose first picture is ``start`` and whose last is ``end``, as Happy Wan answers:
    24 fps and one frame more than the seconds asked for."""
    first, last = (
        ImageOps.fit(Image.open(io.BytesIO(picture)).convert("RGB"), size)
        for picture in (start, end)
    )
    count = duration_s * 24 + 1
    frames = b"".join(Image.blend(first, last, i / (count - 1)).tobytes() for i in range(count))
    with tempfile.TemporaryDirectory(prefix="fake-fal-") as directory:
        path = Path(directory) / "clip.mp4"
        subprocess.run(
            [
                *("ffmpeg", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24"),
                *("-s", f"{size[0]}x{size[1]}", "-r", "24", "-i", "-"),
                *("-vf", "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p"),
                *("-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709"),
                *("-c:v", "libx264", "-preset", "fast", "-crf", "16"),
                *("-movflags", "+faststart", str(path)),
            ],
            input=frames,
            check=True,
            timeout=60,
        )
        return path.read_bytes()


def fake_edited_clip(source: Path) -> bytes:
    """The clip it was sent with its colors turned round, so it is easy to tell apart. As fal
    answered on 2026-12-29 and 2027-01-02, it has 4n + 1 frames: 69 for 72, and all of 61."""
    with tempfile.TemporaryDirectory(prefix="fake-fal-") as directory:
        path = Path(directory) / "clip.mp4"
        counted = subprocess.run(
            [
                *("ffprobe", "-v", "error", "-select_streams", "v:0", "-count_packets"),
                *("-show_entries", "stream=nb_read_packets", "-of", "csv=p=0", str(source)),
            ],
            check=True,
            capture_output=True,
            timeout=60,
        )
        frames = (int(counted.stdout.split(b",")[0]) - 1) // 4 * 4 + 1
        subprocess.run(
            [
                *("ffmpeg", "-v", "error", "-i", str(source), "-an"),
                *("-vf", "negate", "-frames:v", str(frames)),
                *("-c:v", "libx264", "-preset", "fast", "-pix_fmt", "yuv420p"),
                *("-movflags", "+faststart", str(path)),
            ],
            check=True,
            timeout=60,
        )
        return path.read_bytes()


def truncated_clip(clip: bytes) -> bytes:
    return clip[: len(clip) * 6 // 10]


class FakeFal:
    def __init__(
        self,
        media: bytes | None = None,
        *,
        polls_before_complete: int = 2,
        kept: Path | None = None,
    ) -> None:
        self._media = media
        # Uploads by link, and each two-frame job's pair. A dev stack's workers share the folder.
        self._own_folder = None if kept else tempfile.TemporaryDirectory(prefix="fake-fal-kept-")
        self._kept = kept or Path(self._own_folder.name)
        # One per upload, then "accept": http_<code> at the link or put_<code> at the file, "lost"
        # for no answer, or foreign_url.
        self.upload_answers: list[str] = []
        self.polls_before_complete = polls_before_complete
        self.sign_status = 200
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
        self.result_headers: dict[str, str] = {}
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
        """The id says how long the clip is, and its shape if it has two frames: on a dev stack
        another process may have submitted."""
        asked_music = re.search(r"fake-music-(\d+)s-", request_id)
        asked = re.search(r"fake-(\d+)s-", request_id)
        if self._media is not None:
            return self._media
        if asked_music:
            return fake_instrumental(int(asked_music[1]))
        two_frames = re.search(r"fake-(\d+)s-(\d+)x(\d+)-[0-9a-f-]{36}", request_id)
        edited = re.search(r"fake-edit-[0-9a-f-]{36}", request_id)
        if edited:
            return (self._kept / f"{edited[0]}.mp4").read_bytes()
        if two_frames:
            return self._two_frame_clip(two_frames[0], int(two_frames[1]), _size(two_frames))
        return fake_clip(int(asked[1]) if asked else 3)

    def _two_frame_clip(self, request_id: str, seconds: int, size: tuple[int, int]) -> bytes:
        clip = self._kept / f"{request_id}.mp4"
        if not clip.exists():
            pair = [(self._kept / f"{request_id}.{end}").read_bytes() for end in ("start", "end")]
            making = clip.with_suffix(f".{uuid.uuid4()}")
            making.write_bytes(fake_two_frame_clip(*pair, seconds, size))
            making.replace(clip)
        return clip.read_bytes()

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self._answer))

    def seen(self, kind: str) -> int:
        """How many submit, status, result, cancel, token, upload_link, upload, sign, download or
        delete calls it answered."""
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
        if path == "/storage/upload/initiate":
            return self._count("upload_link", self._upload_link())
        if host == "v3.fal.media" and request.method == "PUT":
            return self._count("upload", self._upload(request, path))
        if host == "v3.fal.media":
            content = self._made(path) if self.download_status == 200 else b""
            return self._count("download", httpx.Response(self.download_status, content=content))
        if host == "api.fal.ai" and path == "/v1/storage/files/sign":
            return self._count("sign", self._sign(request))
        if host == "api.fal.ai" and request.method == "DELETE":
            code = self.delete_statuses.pop(0) if self.delete_statuses else 200
            return self._count("delete", httpx.Response(code, json={}))
        raise AssertionError(f"fake fal has no {request.method} {request.url}")

    def _count(self, kind: str, response: httpx.Response) -> httpx.Response:
        self._seen[kind] += 1
        self.on_answer.get(kind, lambda: None)()
        return response

    def _upload_link(self) -> httpx.Response:
        answer = self.upload_answers[0] if self.upload_answers else "accept"
        if answer.startswith("http_"):
            self.upload_answers.pop(0)
            return httpx.Response(int(answer.removeprefix("http_")), json={"detail": "fake"})
        name = f"/files/upload-{uuid.uuid4()}"
        host = "evil.example" if answer == "foreign_url" else "v3.fal.media"
        return httpx.Response(
            200,
            json={
                "upload_url": f"https://v3.fal.media{name}?sig=fake",
                "file_url": f"https://{host}{name}",
            },
        )

    def _upload(self, request: httpx.Request, path: str) -> httpx.Response:
        answer = self.upload_answers.pop(0) if self.upload_answers else "accept"
        if answer == "lost":
            raise httpx.ReadTimeout("fake fal dropped the upload")
        if answer.startswith("put_"):
            return httpx.Response(int(answer.removeprefix("put_")))
        (self._kept / Path(path).name).write_bytes(request.content)
        return httpx.Response(200)

    def _sign(self, request: httpx.Request) -> httpx.Response:
        if self.sign_status != 200:
            return httpx.Response(self.sign_status, json={"error": {"message": "fake"}})
        assert json.loads(request.content).keys() == {"expiration_seconds"}
        return httpx.Response(200, json={"signed_url": f"{request.url.params['url']}?{_SIGNATURE}"})

    def _uploaded(self, link: object) -> Path | None:
        """The upload a submit's link names. Uploads are private, so an unsigned link opens nothing
        for the model, as seen live on 2026-12-29."""
        plain, _, signature = str(link).partition("?")
        if signature != _SIGNATURE:
            return None
        host, _, name = plain.removeprefix("https://").partition("/files/")
        stored = self._kept / name
        known = host == "v3.fal.media" and re.fullmatch(r"upload-[0-9a-f-]{36}", name)
        return stored if known and stored.exists() else None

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
        elif model.endswith("/image-to-video"):
            pair = [self._uploaded(payload.get(f"{end}_image_url")) for end in ("start", "end")]
            if None in pair:
                return httpx.Response(422, json={"detail": "fake fal cannot read an image"})
            shape = payload["aspect_ratio"].replace(":", "x")
            request_id = f"fake-{payload['duration']}s-{shape}-{uuid.uuid4()}"
            for end, upload in zip(("start", "end"), pair, strict=True):
                (self._kept / f"{request_id}.{end}").write_bytes(upload.read_bytes())
        elif model.endswith("/edit-video"):
            source = self._uploaded(payload.get("video_url"))
            if source is None or {"duration", "aspect_ratio"} & payload.keys():
                return httpx.Response(422, json={"detail": "fake fal cannot read this edit"})
            request_id = f"fake-edit-{uuid.uuid4()}"
            (self._kept / f"{request_id}.mp4").write_bytes(fake_edited_clip(source))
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
            return httpx.Response(self.result_status, json={}, headers=self.result_headers)
        if self.result_body is not None:
            return httpx.Response(200, content=self.result_body)
        shape = re.search(r"s-(\d+)x(\d+)-", request_id)
        width, height = _size(shape) if shape else (720, 1280)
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
                    "width": width,
                    "height": height,
                    "fps": 24,
                    "duration": self.reported_duration_s,
                },
                "duration": self.reported_duration_s,
            },
        )


def _size(asked: re.Match[str]) -> tuple[int, int]:
    """720p in the shape a request id ends its match with."""
    width, height = (int(side) for side in asked.groups()[-2:])
    return (720, 720 * height // width) if height > width else (720 * width // height, 720)


@lru_cache(maxsize=1)
def dev_fake() -> FakeFal:
    kept = Path(tempfile.gettempdir()) / "kria-fake-fal"
    kept.mkdir(mode=0o700, exist_ok=True)
    return FakeFal(kept=kept)
