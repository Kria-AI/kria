"""Join dependency recheck after source edits (KRI-1821).

Failure modes written before the implementation:

1. End crop changes while a generation is in flight: the late result must be
   rejected. Nothing is purchased and the current picture is not replaced.
2. Undo/restore after that crop change returns the earlier frame pair hashes.
3. Title, downstream color grade and volume changes must not invalidate a join.
4. Trim, reorder or replace of a source rechecks both affected joins and, when
   pixels change, offers clean cut / keep independent / quote replacement.
5. Removing a join preserves both original source ranges.
6. Logs never contain signed URLs or raw media.
7. Undo after replace must restore the source path, so the pre-replace digest
   and generation ticket still match.
8. A join created for 16:9 must keep that target aspect on later rechecks.
9. Removing a crop that restored the original digest must clear stale.
10. A trim that drops the selected frame outside the new range must flag it
    and sample inside the kept range.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from structlog.testing import capture_logs

from app.services.effect_joins import PIXEL_CHANGE_OPTIONS, EffectJoinStore
from app.services.reference_frames import Framing

pytestmark = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
    reason="ffmpeg/ffprobe not installed",
)

SIGNED_URL = (
    "https://storage.googleapis.com/nova-test/clip.mp4?X-Goog-Signature=cafebabe&X-Goog-Expires=120"
)


def _clip(path: Path, color: str, *, size: str = "160x90", duration: float = 1.2) -> Path:
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"color=c={color}:s={size}:r=10:d={duration}",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-an",
            str(path),
        ],
        check=True,
        capture_output=True,
        timeout=30,
    )
    return path


def _split_clip(path: Path) -> Path:
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=blue:s=160x90:r=10:d=1.2",
            "-vf",
            "drawbox=x=80:y=0:w=80:h=90:color=yellow:t=fill",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-an",
            str(path),
        ],
        check=True,
        capture_output=True,
        timeout=30,
    )
    return path


def _store(tmp_path: Path) -> tuple[EffectJoinStore, Path, Path]:
    start = _clip(tmp_path / "start.mp4", "red")
    end = _split_clip(tmp_path / "end.mp4")
    store = EffectJoinStore(out_dir=tmp_path / "joins")
    store.add_source(
        "src-start",
        path=start,
        revision="r1",
        source_start_s=0.0,
        source_end_s=1.2,
        media_url=SIGNED_URL,
    )
    store.add_source(
        "src-end",
        path=end,
        revision="r1",
        source_start_s=0.0,
        source_end_s=1.2,
    )
    return store, start, end


def test_end_crop_during_generation_rejects_stale_result_and_undo_restores_pair(
    tmp_path: Path,
) -> None:
    store, _start, _end = _store(tmp_path)
    join = store.create_join(
        "join-1",
        start_source_id="src-start",
        end_source_id="src-end",
        start_pts_s=1.0,
        end_pts_s=0.2,
        entry="08",
        target_aspect=16 / 9,
    )
    earlier = (join.start.pixel_hash, join.end.pixel_hash)
    generation = store.begin_generation("join-1")
    assert generation.purchase_count == 0
    store.set_framing(
        "src-end",
        Framing(x=0.5, y=0.0, width=0.5, height=1.0),
    )
    decision = store.accept_generation_result(
        generation.generation_id,
        result_token="late-take",
    )
    assert decision.accepted is False
    assert decision.stale is True
    assert decision.purchase_count == 0
    assert decision.automatic_purchase is False
    assert decision.silent_replacement is False
    assert decision.replaced is False
    assert [option["kind"] for option in decision.options] == list(PIXEL_CHANGE_OPTIONS)
    restored = store.undo("join-1")
    assert (restored.start.pixel_hash, restored.end.pixel_hash) == earlier
    again = store.restore("join-1")
    assert (again.start.pixel_hash, again.end.pixel_hash) == earlier


def test_title_grade_and_volume_do_not_invalidate_join(tmp_path: Path) -> None:
    store, _start, _end = _store(tmp_path)
    join = store.create_join(
        "join-1",
        start_source_id="src-start",
        end_source_id="src-end",
        start_pts_s=1.0,
        end_pts_s=0.2,
        entry="01",
        target_aspect=16 / 9,
    )
    digest = join.dependency_digest
    hashes = (join.start.pixel_hash, join.end.pixel_hash)
    store.set_title("join-1", "Lisbon")
    store.set_color_grade("join-1", "warm")
    store.set_volume("join-1", 0.15)
    current = store.get_join("join-1")
    assert current.stale is False
    assert current.dependency_digest == digest
    assert (current.start.pixel_hash, current.end.pixel_hash) == hashes
    generation = store.begin_generation("join-1")
    accepted = store.accept_generation_result(generation.generation_id, result_token="ok")
    assert accepted.accepted is True
    assert accepted.purchase_count == 0


def test_trim_reorder_and_replace_recheck_joins_and_offer_options(tmp_path: Path) -> None:
    store, start, end = _store(tmp_path)
    store.add_source(
        "src-third",
        path=_clip(tmp_path / "third.mp4", "green"),
        revision="r1",
        source_start_s=0.0,
        source_end_s=1.2,
    )
    store.create_join(
        "join-ab",
        start_source_id="src-start",
        end_source_id="src-end",
        start_pts_s=1.0,
        end_pts_s=0.2,
        entry="02",
        target_aspect=16 / 9,
    )
    store.create_join(
        "join-bc",
        start_source_id="src-end",
        end_source_id="src-third",
        start_pts_s=1.0,
        end_pts_s=0.2,
        entry="03",
        target_aspect=16 / 9,
    )
    trimmed = store.trim_source("src-end", source_start_s=0.2, source_end_s=1.0)
    assert {item.join_id for item in trimmed} == {"join-ab", "join-bc"}
    assert all(item.stale for item in trimmed)
    assert all(
        [option["kind"] for option in item.options] == list(PIXEL_CHANGE_OPTIONS)
        for item in trimmed
    )
    store.undo("join-ab")
    store.undo("join-bc")
    reordered = store.reorder_sources(["src-end", "src-start", "src-third"])
    assert reordered
    assert all(item.automatic_purchase is False for item in reordered)
    replacement = _clip(tmp_path / "replacement.mp4", "white")
    replaced = store.replace_source("src-start", path=replacement, revision="r2")
    assert any(item.join_id == "join-ab" and item.stale for item in replaced)
    # Original files stay on disk; replacement does not delete source ranges.
    assert start.exists() and end.exists()


def test_removal_preserves_both_original_source_ranges(tmp_path: Path) -> None:
    store, _start, _end = _store(tmp_path)
    store.create_join(
        "join-1",
        start_source_id="src-start",
        end_source_id="src-end",
        start_pts_s=1.0,
        end_pts_s=0.2,
        entry="04",
        target_aspect=16 / 9,
    )
    removed = store.remove_join("join-1")
    assert removed.start_range == (0.0, 1.2)
    assert removed.end_range == (0.0, 1.2)
    preserved = store.preserved_ranges("join-1")
    assert preserved["start"] == {"source_id": "src-start", "start_s": 0.0, "end_s": 1.2}
    assert preserved["end"] == {"source_id": "src-end", "start_s": 0.0, "end_s": 1.2}


def test_join_logs_redact_signed_urls_and_raw_media(tmp_path: Path) -> None:
    store, start, _end = _store(tmp_path)
    with capture_logs() as logs:
        join = store.create_join(
            "join-1",
            start_source_id="src-start",
            end_source_id="src-end",
            start_pts_s=1.0,
            end_pts_s=0.2,
            entry="05",
            target_aspect=16 / 9,
        )
        store.begin_generation("join-1")
        store.set_title("join-1", "Hello")
    blob = json.dumps(logs)
    assert "X-Goog-Signature" not in blob
    assert "cafebabe" not in blob
    assert SIGNED_URL not in blob
    raw = start.read_bytes()
    assert raw[:32].hex() not in blob
    assert join.start.pixel_hash in blob or join.start.source_id in blob


def test_undo_after_replace_restores_source_path_and_original_ticket(tmp_path: Path) -> None:
    store, start, _end = _store(tmp_path)
    join = store.create_join(
        "join-1",
        start_source_id="src-start",
        end_source_id="src-end",
        start_pts_s=1.0,
        end_pts_s=0.2,
        entry="06",
        target_aspect=16 / 9,
    )
    earlier = (join.start.pixel_hash, join.end.pixel_hash)
    digest = join.dependency_digest
    ticket = store.begin_generation("join-1")
    replacement = _clip(tmp_path / "white.mp4", "white")
    store.replace_source("src-start", path=replacement, revision="r2")
    restored = store.undo("join-1")
    assert store.sources["src-start"].path == start
    assert store.sources["src-start"].revision == "r1"
    assert (restored.start.pixel_hash, restored.end.pixel_hash) == earlier
    assert restored.dependency_digest == digest
    assert store._current_digest(restored) == digest
    accepted = store.accept_generation_result(ticket.generation_id, result_token="pre-replace")
    assert accepted.accepted is True
    assert accepted.stale is False
    assert accepted.purchase_count == 0


def test_refresh_keeps_the_join_target_aspect(tmp_path: Path) -> None:
    store = EffectJoinStore(out_dir=tmp_path / "joins")
    start = _clip(tmp_path / "land-a.mp4", "red", size="320x180")
    end = _clip(tmp_path / "land-b.mp4", "blue", size="320x180")
    store.add_source(
        "src-start",
        path=start,
        revision="r1",
        source_start_s=0.0,
        source_end_s=1.2,
    )
    store.add_source(
        "src-end",
        path=end,
        revision="r1",
        source_start_s=0.0,
        source_end_s=1.2,
    )
    join = store.create_join(
        "join-1",
        start_source_id="src-start",
        end_source_id="src-end",
        start_pts_s=1.0,
        end_pts_s=0.2,
        entry="07",
        target_aspect=16 / 9,
    )
    assert join.risks == []
    selected = store.select_frames("join-1", start_pts_s=1.0, end_pts_s=0.2)
    assert selected.target_aspect == pytest.approx(16 / 9)
    assert "unsupported_aspect" not in selected.risks
    trimmed = store.trim_source("src-end", source_start_s=0.0, source_end_s=1.1)
    assert trimmed[0].target_aspect == pytest.approx(16 / 9)
    assert "unsupported_aspect" not in trimmed[0].risks


def test_removing_a_crop_clears_stale_when_the_digest_returns(tmp_path: Path) -> None:
    store, _start, _end = _store(tmp_path)
    join = store.create_join(
        "join-1",
        start_source_id="src-start",
        end_source_id="src-end",
        start_pts_s=1.0,
        end_pts_s=0.2,
        entry="08",
        target_aspect=16 / 9,
    )
    digest = join.dependency_digest
    store.set_framing("src-end", Framing(x=0.5, y=0.0, width=0.5, height=1.0))
    cropped = store.get_join("join-1")
    assert cropped.stale is True
    restored = store.set_framing("src-end", None)[0]
    assert restored.dependency_digest == digest
    assert restored.stale is False
    assert restored.options == []


def test_trim_flags_and_clamps_a_frame_outside_the_new_range(tmp_path: Path) -> None:
    store, _start, _end = _store(tmp_path)
    store.create_join(
        "join-1",
        start_source_id="src-start",
        end_source_id="src-end",
        start_pts_s=1.0,
        end_pts_s=0.2,
        entry="01",
        target_aspect=16 / 9,
    )
    trimmed = store.trim_source("src-start", source_start_s=0.0, source_end_s=0.5)[0]
    assert "frame_out_of_range" in trimmed.risks
    assert trimmed.start_pts_s <= 0.5 + 1e-6
    assert trimmed.start.presentation_pts_s <= 0.5 + 1e-6
    assert trimmed.stale is True
