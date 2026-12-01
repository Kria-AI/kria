"""KRI-1718: the scene reference intake takes a reference to an approved teardown with a person in
the loop, and costs nothing in tests.

Written before the script. Each test is a way the intake could go wrong:

* I1 a paid call runs by accident: neither ``--live`` nor ``--replay`` means no model call.
* I2 a reply carries a field or a kind the schema does not have, and it lands in a teardown.
* I3 a draft reaches the shipped file without a person: ``draft`` writes only under its folder;
  ``approve`` needs a passing review and a yes.
* I4 a draft that lies is approved: empty prose, a reused id, words copied from another teardown,
  or a scene the designer's gates refuse (a number she never said).
* I5 an approval reformats the file or loses an entry.
* I6 the intake only reads stills: a video reference gives its frames too.
* I7 the end to end run: still frames to an approved sixth teardown in a copy of the file, which the
  variety report then reads.
* I8 the measurements lie: the background, tone and accent of a known render come back.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from app.cli import scene_intake as intake
from app.cli import scene_variety_report as variety

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
HEALTHY = FIXTURES / "scene_frame_check" / "healthy"
REPLY = FIXTURES / "scene_intake" / "reply.json"


def _frames() -> list[bytes]:
    return [path.read_bytes() for path in sorted(HEALTHY.glob("f*.jpg"))]


def _no_model(*_: Any) -> str:
    raise AssertionError("a model was called")


@pytest.fixture
def teardowns(tmp_path: Path) -> Path:
    copy = tmp_path / "scene_teardowns.json"
    shutil.copy(intake.TEARDOWNS, copy)
    return copy


def _draft(tmp_path: Path, teardowns: Path, *, replay: bool = True) -> Path:
    intake.draft(
        name="Hook stat",
        frames=_frames(),
        out_dir=tmp_path / "out",
        drafter=intake.replay_drafter(REPLY) if replay else None,
        teardowns=teardowns,
    )
    return tmp_path / "out" / "hook_stat" / "draft.json"


def _rewrite(path: Path, **examples: dict[str, Any]) -> None:
    """What the person does after a draft: new words for each example."""
    document = json.loads(path.read_text())
    for language, fields in examples.items():
        document["entry"]["examples"][language].update(fields)
    path.write_text(json.dumps(document, ensure_ascii=False))


def _person_writes_new_words(path: Path) -> None:
    _rewrite(
        path,
        en={"prompt": "Put the 73 percent hook number on screen"},
        tr={"prompt": "Yüzde 73 kanca sayısını ekrana koy"},
    )


def test_a_draft_without_live_or_replay_calls_no_model(tmp_path: Path, teardowns: Path) -> None:
    path = _draft(tmp_path, teardowns, replay=False)
    document = json.loads(path.read_text())
    assert document["reply"] is None and "dry_run" in document
    assert document["entry"]["use_when"] == ""
    assert teardowns.read_bytes() == intake.TEARDOWNS.read_bytes()
    assert sorted(p.name for p in path.parent.iterdir()) == [
        "draft.json",
        "frame-0.jpg",
        "frame-1.jpg",
        "frame-2.jpg",
    ]


@pytest.mark.parametrize(
    "reply",
    [
        {"kind": "carousel"},
        {"extra": "a field the schema does not have"},
        {"use_when": ""},
    ],
    ids=["unknown_kind", "extra_field", "empty_prose"],
)
def test_a_reply_off_the_schema_is_refused_and_kept(
    tmp_path: Path, teardowns: Path, reply: dict[str, Any]
) -> None:
    bad = tmp_path / "reply.json"
    bad.write_text(json.dumps({**json.loads(REPLY.read_text()), **reply}))
    with pytest.raises(SystemExit, match="misses the schema"):
        intake.draft(
            name="Hook stat",
            frames=_frames(),
            out_dir=tmp_path / "out",
            drafter=intake.replay_drafter(bad),
            teardowns=teardowns,
        )
    assert (tmp_path / "out" / "hook_stat" / "reply.raw.txt").exists()


def test_a_draft_is_refused_until_a_person_writes_new_words(
    tmp_path: Path, teardowns: Path
) -> None:
    path = _draft(tmp_path, teardowns)
    result = intake.review(path, teardowns=teardowns)
    failed = {c["check"] for c in result["checks"] if not c["ok"]}
    assert failed == {
        "en: words are not a copy of another teardown",
        "tr: words are not a copy of another teardown",
    }
    assert not intake.approve(path, by="test", teardowns=teardowns, confirm=_no_model)


def test_a_number_she_never_said_is_refused_by_the_designers_gates(
    tmp_path: Path, teardowns: Path
) -> None:
    path = _draft(tmp_path, teardowns)
    _person_writes_new_words(path)
    document = json.loads(path.read_text())
    scene = document["entry"]["examples"]["en"]["scene"]
    stat = next(node for node in scene["nodes"] if node["type"] == "big_number")
    stat["value"] = 91
    _rewrite(path, en={"scene": scene})
    result = intake.review(path, teardowns=teardowns)
    gate = next(c for c in result["checks"] if c["check"] == "en: passes the designer's gates")
    assert not gate["ok"] and "ungrounded_number" in gate["detail"]


def test_a_reused_id_is_refused(tmp_path: Path, teardowns: Path) -> None:
    path = _draft(tmp_path, teardowns)
    _person_writes_new_words(path)
    document = json.loads(path.read_text())
    document["entry"]["id"] = "big_number"
    path.write_text(json.dumps(document, ensure_ascii=False))
    result = intake.review(path, teardowns=teardowns)
    assert not next(c for c in result["checks"] if c["check"] == "id is new")["ok"]


def test_approve_needs_a_yes(tmp_path: Path, teardowns: Path) -> None:
    path = _draft(tmp_path, teardowns)
    _person_writes_new_words(path)
    before = teardowns.read_bytes()
    assert not intake.approve(path, by="test", teardowns=teardowns, confirm=lambda _: "n")
    assert teardowns.read_bytes() == before


def test_the_file_format_round_trips_exactly() -> None:
    text = intake.TEARDOWNS.read_text(encoding="utf-8")
    assert intake.dumps(json.loads(text)) == text


def test_a_reference_scene_becomes_an_approved_teardown_the_variety_report_reads(
    tmp_path: Path, teardowns: Path
) -> None:
    path = _draft(tmp_path, teardowns)
    _person_writes_new_words(path)
    review = intake.review(path, teardowns=teardowns)
    assert review["ok"], [c for c in review["checks"] if not c["ok"]]
    before = json.loads(teardowns.read_text())
    assert intake.approve(path, by="test", teardowns=teardowns, confirm=lambda _: "y")
    after = json.loads(teardowns.read_text())
    assert after["teardowns"][:-1] == before["teardowns"]
    added = after["teardowns"][-1]
    assert (added["id"], added["approved_by"]) == ("hook_stat", "test")
    assert added["use_when"] == json.loads(REPLY.read_text())["use_when"]
    corpus, invalid = variety.load_corpus(teardowns=teardowns)
    assert not invalid
    assert {"teardown/hook_stat/en", "teardown/hook_stat/tr"} <= {s.scene_id for s in corpus}


def test_the_measurements_read_a_known_render() -> None:
    measured = intake.measure(_frames())
    background = [int(measured["background"][i : i + 2], 16) for i in (1, 3, 5)]
    assert max(abs(a - b) for a, b in zip(background, (0x10, 0x18, 0x28), strict=True)) <= 8
    assert measured["tone"] == "dark"
    red, green, blue = (int(measured["accent"][i : i + 2], 16) for i in (1, 3, 5))
    assert red > 180 and green > 150 and blue < 90  # the reference's yellow kicker
    assert len(measured["ink_blocks"]) >= 3


def test_a_video_reference_gives_three_frames(tmp_path: Path) -> None:
    video = tmp_path / "ref.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-framerate",
            "2",
            "-pattern_type",
            "glob",
            "-i",
            str(HEALTHY / "f*.jpg"),
            "-pix_fmt",
            "yuv420p",
            "-y",
            str(video),
        ],
        check=True,
        timeout=60,
    )
    frames = intake.read_frames([], video)
    assert len(frames) == 3 and all(frame[:3] == b"\xff\xd8\xff" for frame in frames)
