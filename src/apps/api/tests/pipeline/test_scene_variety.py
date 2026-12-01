"""KRI-1718: the scene variety report fails when designed scenes drift to one look.

The report is the proof (`python -m app.cli.scene_variety_report`, `.scene-variety/report.json`);
these tests are the ways it could be wrong, written before it (V-numbers in its docstring). They
judge documents only: the API test job has no scene renderer, so nothing here draws a frame.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from app.cli import scene_variety_report as rep
from app.pipeline import scene_variety as sv


def _features(layouts: list[str], languages: list[str] | None = None) -> list[sv.SceneFeatures]:
    """Scenes even on every axis but layout; languages alternate unless given."""
    return [
        sv.SceneFeatures(
            scene_id=f"s{i}",
            language=languages[i] if languages else ("en", "tr")[i % 2],
            source="test",
            layout=layout,
            palette=f"p{i % 5}",
            parts=f"k{i % 5}",
            motion=f"m{i % 5}",
            settled_frame=0,
        )
        for i, layout in enumerate(layouts)
    ]


def _mix(top: int, n: int = 20) -> list[str]:
    """``top`` scenes in layout A, the rest spread over four others."""
    return ["A"] * top + [f"B{i % 4}" for i in range(n - top)]


@pytest.mark.parametrize(("top", "fails"), [(11, True), (10, False)])
def test_the_ticket_bar_is_more_than_half_of_twenty_in_one_layout(top: int, fails: bool) -> None:
    features = _features(_mix(top))
    failures = sv.judge_corpus(features)["failures"]
    layout = [f for f in failures if f["axis"] == "layout" and f["stratum"] == "all"]
    assert bool(layout) is fails, failures


def test_a_corpus_too_small_to_judge_fails() -> None:
    failures = sv.judge_corpus(_features(["A", "B", "C"]))["failures"]
    assert [f["check"] for f in failures] == ["too_small"]


def test_a_collapse_in_one_language_is_named_in_that_language() -> None:
    english = [f"E{i % 5}" for i in range(10)]
    turkish = ["T"] * 6 + ["E1", "E2", "E3", "E4"]
    features = _features(english + turkish, ["en"] * 10 + ["tr"] * 10)
    failures = sv.judge_corpus(features)["failures"]
    assert [(f["stratum"], f["axis"]) for f in failures] == [("tr", "layout")]


def test_the_layout_ignores_words_colours_and_background() -> None:
    corpus, _ = rep.load_corpus()
    template = next(s.doc for s in corpus if s.scene_id == "reference/big_number")
    skins = [rep.reskin(template, i) for i in range(5)]
    features = rep.describe([rep.CorpusScene(f"r{i}", "en", "t", d) for i, d in enumerate(skins)])
    original = rep.describe([rep.CorpusScene("o", "en", "t", template)])[0]
    assert {f.layout for f in features} == {original.layout}
    assert len({f.palette for f in features}) >= 4


def test_the_report_passes_today_and_every_control_gets_its_verdict(tmp_path: Path) -> None:
    report = rep.run(out_dir=str(tmp_path), render=False)
    written = json.loads((tmp_path / "report.json").read_text())
    assert written["ok"] is True, (written["verdict"]["failures"], written["failed_controls"])
    assert written["corpus"]["n"] >= 20 and not written["corpus"]["invalid"]
    assert set(written["corpus"]["by_language"]) == {"en", "tr"}
    by_name = {c["name"]: c for c in report["controls"]}
    assert by_name["reskinned_layout_takes_11_of_20"]["got"] == "fail"
    assert by_name["reskinned_layout_takes_11_of_20"]["palettes"] > 1
    assert by_name["layout_10_of_20"]["got"] == "pass"
    assert {c["got"] for c in report["controls"] if c["expected"] == "fail"} == {"fail"}
    assert written["rendered"] is False


def test_a_corpus_scene_the_checker_refuses_fails_the_report(tmp_path: Path) -> None:
    cassettes = tmp_path / "cassettes"
    shutil.copytree(rep.CASSETTES, cassettes)
    broken = cassettes / "en_big_number.json"
    fixture = json.loads(broken.read_text())
    answer = json.loads(fixture["raw_text"])
    answer["scene"]["nodes"] = []
    fixture["raw_text"] = json.dumps(answer)
    broken.write_text(json.dumps(fixture))
    scenes, invalid = rep.load_corpus(cassettes=cassettes)
    assert [row["scene_id"] for row in invalid] == ["cassette/en_big_number"]
    assert all(scene.scene_id != "cassette/en_big_number" for scene in scenes)


def test_the_cli_exits_zero_on_todays_corpus(tmp_path: Path) -> None:
    assert rep.main(["--out", str(tmp_path), "--no-render"]) == 0
