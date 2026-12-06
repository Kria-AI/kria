"""KRI-443 follow-up: phone narrated / voiceover-montage / subtitled writers feed the
live plan blocks once their device request is pinned (the guided and unified-montage
phone paths already do, through `_guided_execution_plan`).

Without this the thread kept only the seven `waiting` blocks for the whole device
render ("Planning - 0 of 7 decided").
"""

from __future__ import annotations

import copy
from unittest.mock import MagicMock

import pytest

from app.config import settings
from app.kria import plan_blocks
from app.services.device_render import device_status
from app.tasks import generative_build as gb
from tests.tasks import test_phone_montage_dispatch as montage
from tests.tasks import test_phone_subtitled_narrated_dispatch as phone


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    mock = MagicMock()
    monkeypatch.setattr(plan_blocks, "emit_plan_blocks", mock)
    monkeypatch.setattr(plan_blocks, "emit_post_caption", MagicMock())
    monkeypatch.setattr(settings, "live_plan_review_enabled", True)
    return mock


def _only_emit(sent: MagicMock, job) -> dict[str, dict]:
    assert sent.call_count == 1
    return _pinned_emit(sent, job)


def _pinned_emit(sent: MagicMock, job) -> dict[str, dict]:
    """The blocks reported once the device request is pinned: the last emit. Any emit before
    it is progress while the server prepares the edit, so it may only say `deciding`."""
    *progress, pinned = sent.call_args_list
    assert all(b["state"] == "deciding" for call in progress for b in call.args[1])
    job_id, blocks = pinned.args
    assert job_id == str(job.id)
    assert [b["section_id"] for b in blocks] == list(plan_blocks.SECTION_ORDER)
    by_id = {b["section_id"]: b for b in blocks}
    # post_caption is resolved right after by `emit_post_caption` (generated or skipped).
    assert by_id.pop("post_caption")["state"] == "deciding"
    assert {b["state"] for b in by_id.values()} == {"decided"}
    return by_id


def _shown(sent: MagicMock) -> dict[str, str]:
    """What the feed shows right now: each reported section at the furthest state it reached
    (the client's reducer only ever moves a section forward)."""
    shown: dict[str, str] = {}
    for call in sent.call_args_list:
        for b in call.args[1]:
            rank = plan_blocks.STATE_RANK
            if rank[b["state"]] >= rank[shown.get(b["section_id"], "waiting")]:
                shown[b["section_id"]] = b["state"]
    return shown


def test_narrated_emits_decided_blocks(monkeypatch, sent) -> None:
    job, *_ = phone._setup_narrated(
        monkeypatch, extra_candidates={"creator_strategy": {"opening_title": "Cacio e pepe"}}
    )
    gb._run_generative_job(str(job.id))

    assert job.status == "awaiting_device"
    by_id = _only_emit(sent, job)
    assert by_id["title"]["summary"] == "Cacio e pepe"
    assert by_id["clips"]["summary"] == "3 clips · 12s"
    assert by_id["captions"]["summary"].endswith(("caption", "captions"))
    assert by_id["music"]["summary"] == "Your voiceover"
    for section in ("sfx", "overlays", "look"):
        assert by_id[section]["skipped"] is True
    # Contract v2 payloads ride along with the unchanged summaries.
    assert by_id["title"]["payload"]["text"] == "Cacio e pepe"
    assert by_id["title"]["payload"].get("bar_id")
    clips = by_id["clips"]["payload"]
    assert [c["index"] for c in clips["clips"]] == [0, 1, 2]
    assert all(c["end_s"] > c["start_s"] for c in clips["clips"])
    assert clips["clips"][-1].get("transition") is None  # nothing leaves the last clip
    assert by_id["captions"]["payload"]["count"] == len(by_id["captions"]["payload"]["lines"])
    assert by_id["music"]["payload"]["source"] == "voiceover"


def test_narrated_without_a_title_skips_only_the_title(monkeypatch, sent) -> None:
    job, *_ = phone._setup_narrated(monkeypatch)
    gb._run_generative_job(str(job.id))

    by_id = _only_emit(sent, job)
    assert by_id["title"]["skipped"] is True
    assert by_id["clips"]["skipped"] is False


def test_subtitled_emits_decided_blocks(monkeypatch, sent) -> None:
    job, *_ = phone._setup_subtitled(monkeypatch)
    gb._run_generative_job(str(job.id))

    assert job.status == "awaiting_device"
    by_id = _pinned_emit(sent, job)
    assert by_id["clips"]["summary"].startswith("1 clip")
    assert by_id["captions"]["skipped"] is False
    assert by_id["music"]["skipped"] is True


def _record_feed_at(monkeypatch, sent: MagicMock, owner, name: str, step: str, seen: dict) -> None:
    """Wrap `owner.name` so the feed on screen when that slow step STARTS is kept in `seen`."""
    original = getattr(owner, name)

    def wrapped(*args, **kwargs):
        seen.setdefault(step, _shown(sent))
        return original(*args, **kwargs)

    monkeypatch.setattr(owner, name, wrapped)


@pytest.mark.parametrize("title", [None, "How I made my park post with AI"])
def test_subtitled_feed_moves_while_the_server_prepares_it(monkeypatch, sent, title) -> None:
    """KRI-1765 (prod thread cb570d17, job 2013d1bb, 2026-12-05): a 163 s Talking take spent
    42 s on the server (footage analysis, cleanup, caption correction, text placement) before
    its device request was pinned. Nothing reached the feed between the dispatch's eight
    `waiting` blocks and the pinned `decided` ones, so the phone sat on "Planning · 0 of 8
    decided" with an empty bar and the creator took the healthy job for a stuck one.

    Each slow step now starts with its section `deciding` on the feed. Nothing reads `decided`
    before the pin: on a phone render the device paces `decided`, so an early one would step
    back once the build starts."""
    import app.pipeline.transcribe as transcribe_mod

    job, *_ = phone._setup_subtitled(monkeypatch)
    if title:
        job.all_candidates["creator_strategy"] = {"opening_title": title}
    seen: dict[str, dict[str, str]] = {}
    _record_feed_at(monkeypatch, sent, gb, "_ingest_clips", "footage", seen)
    _record_feed_at(monkeypatch, sent, transcribe_mod, "transcribe_whisper_cached", "speech", seen)
    _record_feed_at(monkeypatch, sent, gb, "_phone_protected_plan", "text", seen)

    gb._run_generative_job(str(job.id))

    assert job.status == "awaiting_device"
    assert seen["footage"] == {"clips": "deciding"}
    assert seen["speech"] == {"clips": "deciding", "captions": "deciding"}
    # The title is worked on only when the creator asked for one (no "Not used" spinner).
    assert seen["text"] == {
        "clips": "deciding",
        "captions": "deciding",
        **({"title": "deciding"} if title else {}),
    }
    by_id = _pinned_emit(sent, job)
    assert by_id["title"]["skipped"] is (title is None)
    if title:
        assert by_id["title"]["summary"] == title


def test_voiceover_montage_emits_decided_blocks(monkeypatch, sent) -> None:
    job, *_ = montage.setup(monkeypatch)
    gb._run_generative_job(str(job.id))

    assert job.status == "awaiting_device"
    by_id = _only_emit(sent, job)
    assert by_id["clips"]["summary"].startswith("2 clips")
    assert by_id["music"]["summary"] == "Your voiceover"
    assert by_id["title"]["skipped"] is True


def test_voiceover_montage_with_a_matched_track_names_it(monkeypatch, sent) -> None:
    # A catalog track reaches a phone job only with the song rule's kill switch off
    # (`CREATOR_JOBS_NEVER_AUTO_MATCH_CATALOG_SONG_ENABLED=false`): this pins the block wording
    # for that legacy path.
    monkeypatch.setattr(settings, "creator_jobs_never_auto_match_catalog_song_enabled", False)
    job, snapshot, candidates, _cloud = montage._voiceover_with_track_setup(
        monkeypatch,
        verified_features=[
            "basicComposition",
            "local1080Export",
            "crossfade",
            "audioMix",
            "narrationAudio",
            "musicBed",
        ],
    )
    gb._run_phone_voiceover_montage_job(str(job.id), snapshot, candidates, ownership_epoch=3)

    by_id = _only_emit(sent, job)
    assert by_id["music"]["summary"] != "Your voiceover"
    assert by_id["music"]["detail"] == "Under your voiceover"


@pytest.mark.parametrize("path", ["narrated", "subtitled", "montage"])
def test_flag_off_emits_nothing(monkeypatch, path) -> None:
    sent = MagicMock()
    monkeypatch.setattr(plan_blocks, "emit_plan_blocks", sent)
    monkeypatch.setattr(settings, "live_plan_review_enabled", False)
    job = {
        "narrated": lambda: phone._setup_narrated(monkeypatch)[0],
        "subtitled": lambda: phone._setup_subtitled(monkeypatch)[0],
        "montage": lambda: montage.setup(monkeypatch)[0],
    }[path]()
    gb._run_generative_job(str(job.id))

    assert job.status == "awaiting_device"
    sent.assert_not_called()


@pytest.mark.parametrize("path", ["narrated", "subtitled"])
def test_a_feed_failure_never_fails_the_render(monkeypatch, path) -> None:
    monkeypatch.setattr(settings, "live_plan_review_enabled", True)
    monkeypatch.setattr(plan_blocks, "_emit", MagicMock(side_effect=RuntimeError("db down")))
    monkeypatch.setattr(
        plan_blocks, "blocks_from_phone_recipe", MagicMock(side_effect=RuntimeError("boom"))
    )
    # KRI-1765: the subtitled writer also reports progress before the pin.
    monkeypatch.setattr(plan_blocks, "block", MagicMock(side_effect=ValueError("bad section")))
    setup = phone._setup_narrated if path == "narrated" else phone._setup_subtitled
    job, *_ = setup(monkeypatch)
    gb._run_generative_job(str(job.id))

    assert job.status == "awaiting_device"


def test_redelivery_does_not_emit_again(monkeypatch, sent) -> None:
    job, *_ = phone._setup_subtitled(monkeypatch)
    gb._run_generative_job(str(job.id))
    _pinned_emit(sent, job)
    emitted = sent.call_count
    first_request = device_status(job, "subtitled").request

    gb._run_phone_subtitled_job(
        str(job.id), copy.deepcopy(job.assembly_plan), job.all_candidates, ownership_epoch=3
    )
    assert device_status(job, "subtitled").request == first_request
    # A redelivery stops before any work, so it reports no progress either.
    assert sent.call_count == emitted
