"""KRI-1726: the matcher's stale-analysis backfill must not pay Gemini to re-analyse a
generated image the creator accepted.

Ways this can fail (written before the test, per the repo testing rules):

1. `analysis_is_stale` flags a generated image (`source: "generated"`, no
   `analysis_version`) as pre-v6, so every overlay-matcher run dispatches a paid
   `analyze_pool_asset(refresh=True)` for it.
2. That refresh succeeds and replaces Kria's own analysis with `image_metadata`: the row
   stops being `source: "generated"` and loses its title / `generation_prompt` grounding.
3. That refresh fails (provider error, budget) and keeps the old analysis, so the next
   matcher run pays again, and again, on every run.
4. A refresh already on the queue (dispatched by a worker running the old code during a
   deploy) still downloads the image and calls Gemini.
5. The guard is too wide (keyed on `kind == "image"` or a missing version) and a real photo
   with a genuinely stale analysis is no longer refreshed.
6. Rows admitted before the prompt was kept (`{width, height, source, model}` only) are
   still treated as stale.

The matcher and the refresh task run for real against in-memory rows shared between them;
the only fake is the Gemini client, whose `generate_content` calls are counted per row.
No test here can reach a real model.
"""

from __future__ import annotations

import copy
import json
from types import SimpleNamespace

import pytest

import app.tasks.autoplace as ap
from app.services.generated_image_grounding import generated_image_analysis
from app.services.generated_scenes import GENERATED_SCENE_SOURCE
from tests.tasks.test_autoplace_tasks import (
    JOB_ID,
    USER_ID,
    VARIANT_ID,
    _Job,
    _patch_analyze_pool_common,
    _patch_common,
    _patch_image_gemini,
    _PoolAsset,
    _variant,
)

_IMAGE_ANSWER = json.dumps(
    {
        "subject": "matcha whisk",
        "description": "a bamboo whisk on a linen cloth",
        "on_screen_text": "",
        "brands": [],
        "kind_hint": "photo",
    }
)


def _accepted_generated_image() -> _PoolAsset:
    """The row `admit_generated_media` writes when the creator accepts a generated image."""
    asset = _PoolAsset(kind="image")
    asset.status = "ready"
    asset.media_status = "ready"
    asset.source_filename = "generated.png"
    asset.user_context = "Matcha whisk"
    asset.analysis = {
        **generated_image_analysis(
            width=1024,
            height=1536,
            model="gpt-image-1",
            prompt="a bamboo matcha whisk on linen, soft morning light",
            title="Matcha whisk",
        ),
        "has_alpha": False,
        "dims_upright": True,
    }
    return asset


def _photo_with_stale_analysis() -> _PoolAsset:
    """Control: a real upload analysed before the image freshness floor (v6)."""
    asset = _PoolAsset(kind="image")
    asset.status = "ready"
    asset.media_status = "ready"
    asset.source_filename = "cafe.png"
    asset.user_context = ""
    asset.analysis = {"subject": "cafe counter", "source": "image_metadata", "analysis_version": 2}
    return asset


def _run_matcher(monkeypatch, pool: list[_PoolAsset], dispatched: list[str]) -> None:
    job = _Job(_variant())
    _patch_common(monkeypatch, job, pool, gemini_key=None)
    words = [{"word": "matcha", "start_s": 0.0, "end_s": 0.5}]
    monkeypatch.setattr("app.services.transcript_source.words_from_variant", lambda _v: words)
    monkeypatch.setattr(
        "app.services.transcript_source.transcript_source", lambda _v, **_kw: (words, "hash")
    )
    monkeypatch.setattr("app.services.overlay_autoplace.heuristic_match", lambda *_a, **_kw: [])
    monkeypatch.setattr("app.services.overlay_autoplace.build_suggestions", lambda *_a, **_kw: [])

    def _queue_refresh(*, args, kwargs, queue):  # noqa: ANN001
        assert kwargs == {"refresh": True}
        dispatched.append(args[0])

    monkeypatch.setattr(ap.analyze_pool_asset, "apply_async", _queue_refresh)

    ap.match_overlay_suggestions(JOB_ID, VARIANT_ID, USER_ID)

    assert job.assembly_plan["variants"][0].get("overlay_suggest_status") is not None


def _run_queued_refreshes(
    monkeypatch, pool: list[_PoolAsset], dispatched: list[str], response
) -> dict[str, int]:
    """Drain the background refreshes the matcher queued, as a worker would, and count the
    Gemini calls each one made."""
    by_id = {str(asset.id): asset for asset in pool}
    calls: dict[str, int] = {}
    for asset_id in dispatched:
        asset = by_id[asset_id]
        _patch_analyze_pool_common(monkeypatch, asset, gemini_key="gemini-key")
        generate = _patch_image_gemini(monkeypatch, lambda **_kw: response)
        ap.analyze_pool_asset.run(asset_id, refresh=True)
        calls[asset_id] = calls.get(asset_id, 0) + generate.call_count
    dispatched.clear()
    return calls


@pytest.mark.parametrize(
    ("response", "photo_calls"),
    [
        # Gemini answers: the photo's refresh brings it to the current version, so the
        # second matcher run has nothing left to refresh.
        pytest.param(SimpleNamespace(text=_IMAGE_ANSWER), 1, id="provider_answers"),
        # Gemini fails: a refresh keeps the old analysis, so every run tries again.
        pytest.param(SimpleNamespace(text="not json"), 2, id="provider_fails"),
    ],
)
def test_matcher_runs_never_pay_to_reanalyse_an_accepted_generated_image(
    monkeypatch, response, photo_calls: int
) -> None:
    generated = _accepted_generated_image()
    photo = _photo_with_stale_analysis()
    pool = [generated, photo]
    written_by_kria = copy.deepcopy(generated.analysis)
    dispatched: list[str] = []
    calls: dict[str, int] = {}

    for _run in range(2):
        _run_matcher(monkeypatch, pool, dispatched)
        for asset_id, count in _run_queued_refreshes(
            monkeypatch, pool, dispatched, response
        ).items():
            calls[asset_id] = calls.get(asset_id, 0) + count

    assert calls.get(str(generated.id), 0) == 0
    assert generated.analysis == written_by_kria
    # Red control: the same two runs still pay to refresh a genuinely stale photo, so the
    # zero above is the guard, not a harness that never reaches Gemini.
    assert calls.get(str(photo.id), 0) == photo_calls


def _generated_scene() -> _PoolAsset:
    asset = _PoolAsset(kind="video")
    asset.status = "ready"
    asset.source_filename = "scene.mp4"
    asset.analysis = {"source": GENERATED_SCENE_SOURCE, "duration_s": 4.0}
    return asset


@pytest.mark.parametrize(
    "make_asset",
    [
        pytest.param(_accepted_generated_image, id="generated_image"),
        pytest.param(_generated_scene, id="generated_scene"),
    ],
)
def test_refresh_already_queued_for_a_kria_visual_makes_no_model_call(
    monkeypatch, make_asset
) -> None:
    """A refresh dispatched before the fix deployed is dropped before download or Gemini."""
    asset = make_asset()
    before = copy.deepcopy(asset.analysis)
    _patch_analyze_pool_common(monkeypatch, asset, gemini_key="gemini-key")
    downloads: list[str] = []
    monkeypatch.setattr("app.storage.download_to_file", lambda path, _l: downloads.append(path))
    generate = _patch_image_gemini(monkeypatch, lambda **_kw: SimpleNamespace(text=_IMAGE_ANSWER))
    video_analyses: list[str] = []
    monkeypatch.setattr(
        ap, "_analyze_video", lambda *_a, **_kw: video_analyses.append("called") or None
    )

    ap.analyze_pool_asset.run(str(asset.id), refresh=True)

    assert generate.call_count == 0
    assert video_analyses == []
    assert downloads == []
    assert asset.analysis == before
    assert asset.status == "ready"


@pytest.mark.parametrize(
    "analysis",
    [
        pytest.param(
            {"width": 1024, "height": 1536, "source": "generated", "model": "gpt-image-1"},
            id="admitted_before_grounding",
        ),
        pytest.param(
            generated_image_analysis(width=1, height=1, model=None, prompt="", title=""),
            id="no_title_no_prompt",
        ),
    ],
)
def test_older_generated_image_rows_are_not_stale(analysis: dict) -> None:
    assert ap.analysis_is_stale(analysis, kind="image") is False
    assert ap.analysis_is_stale(analysis) is False
