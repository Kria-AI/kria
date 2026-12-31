"""KRI-1979: "time stamp is from 1:19 to 1:30", then Kria asks which part of the song it was.

Lip-sync, several clips, the creator's own song. The planner's song gate read only the range the
card stores, never the message, so it asked for what was typed right above the card.

The message is the ticket's; the song and the clips' places are made up. The gate, the planner and
the step that stores the draft's range are the real ones. The model's reading of the message
(`song_part`) is supplied by the test: whether the live model fills it is not measured here.

Failure modes written before the fix (each has a test below):
 1. the card is still shown;
 2. the draft is made, but the render matches the clips against the whole song again;
 3. times that are not about the song (a clip trim, the time of day, one time, three times) are
    taken as the part;
 4. times that contradict where a clip surely sits are believed;
 5. an old message beats a range the creator set, cleared or was asked about later;
 6. the part is stored on a song that was replaced meanwhile, or over a newer range;
 7. nothing tells the creator which part was used;
 8. a song order answered later drops the part;
 9. the switch off changes today's answers;
10. a part she ruled out, or a clip trim, that overlaps where the clips fit is taken as the part;
11. the model names a part nobody typed, or a malformed one breaks the whole draft;
12. the model is never told about the field, or the field outlives the turn that read it.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.agents._creator_wire import MODEL_HIDDEN
from app.agents._schemas.creator_agent import SongPart
from app.agents.main_creator import MainCreatorAgent
from app.config import settings
from app.database import engine as async_engine
from app.database import sync_session
from app.kria import planner
from app.kria.planner import PlannedKriaTurn
from app.models import CreationThread, PlanItem
from app.services.choice_questions import tag_event
from app.services.song_range import SongRange, typed_song_range
from app.tasks.kria_runtime import _store_typed_song_part, run_kria_turn
from tests.agents.test_main_creator_agent import _input
from tests.agents.test_main_creator_user_song import _raw, _render, _song_input
from tests.kria.test_planner_song_order import (
    GEN,
    _alignment,
    _call,
    _conf,
    _Db,
    _gate,
    _item,
    _manifest,
    _patch_policy,
    _propose,
    _range_asked,
    _strategy,
)
from tests.kria.test_runtime_postgres_integration import _seed_runtime_project, _submit
from tests.kria.test_runtime_talking_first_draft import _talking_plan
from tests.services.test_song_range_question import _take

MESSAGE = "Added the right one, time stamp is from 1:19 to 1:30"
PART = SongRange(79.0, 90.0)
CHOSEN = SongPart(start_s=79.0, end_s=90.0)
SONG = {"status": "ready", "duration_s": 200.0, "lines": [{"start_s": 12.0, "end_s": 15.0}]}


def _said(text, event_type="user_message", **payload):
    return tag_event("user", payload, event_type, text)


def _song():
    """Two clips that could sit in the first chorus (1:20) or its repeat (2:25)."""
    return _item(
        _alignment(
            _take("a", (145.0, 0.6), (80.0, 0.55)),
            _take("b", (150.0, 0.6), (84.0, 0.55)),
        ),
        analysis=SONG,
    )


@pytest.fixture(autouse=True)
def _on(monkeypatch):
    monkeypatch.setattr(settings, "user_song_montage_enabled", True)
    monkeypatch.setattr(settings, "song_filming_range_enabled", True)
    monkeypatch.setattr(settings, "song_alignment_turn_deadline_s", 0.0)


def _part(start_s=79.0, end_s=90.0):
    """The strategy of a model that read this part of the song as the creator's choice."""
    return _strategy(song_part=SongPart(start_s=start_s, end_s=end_s))


def _parsed(**fields):
    """What a model answer becomes on its way to the gate."""
    return MainCreatorAgent(None).parse(_raw(**fields), _song_input()).action.strategy


def _thread(monkeypatch, *events):
    monkeypatch.setattr(planner, "_load_thread_events", AsyncMock(return_value=list(events)))


@pytest.mark.parametrize(
    "text",
    [MESSAGE, "Şarkının 1:19'dan 1:30'a kadar olan kısmı", "Lied 1:19 - 1:30", "1:19–1:30"],
)
async def test_the_typed_part_is_used_and_not_asked_for(monkeypatch, text):
    _thread(monkeypatch, _said(text))
    result = await _gate(_Db(_song()), _manifest("a", "b"), _part())
    assert result.plan is None
    assert (result.typed_range, result.song_generation) == (PART, GEN)


@pytest.mark.parametrize(
    "text",
    [
        "Don't use 1:19–1:30 of the song",
        "Trim the clip from 1:19 to 1:30; leave the song alone",
        "Şarkının 1:19–1:30 arasını kullanma",
        "Klibi 1:19'dan 1:30'a kırp, şarkıya dokunma",
    ],
)
async def test_the_same_times_said_about_something_else_choose_no_part(monkeypatch, text):
    """The clips fit 1:19-1:30, so only the model's reading separates these from a choice."""
    _thread(monkeypatch, _said(text))
    result = await _gate(_Db(_song()), _manifest("a", "b"), _strategy())
    assert result.plan.song_range_question is not None
    assert result.typed_range is None
    planned = SimpleNamespace(typed_song_part=None)
    assert _stored(part=planned.typed_song_part)[0] == (None, None)


async def test_one_part_ruled_out_and_another_chosen(monkeypatch):
    _thread(monkeypatch, _said("Not 2:22-2:35, use 1:19-1:30"))
    result = await _gate(_Db(_song()), _manifest("a", "b"), _part())
    assert result.typed_range == PART


@pytest.mark.parametrize(
    ("text", "part"),
    [
        ("Make a lip-sync video", (79, 90)),  # nobody typed it
        ("Start at 1:19", (79, 90)),
        ("Use 1:19 to 1:35", (79, 90)),
        ("Filmed between 14:05 and 14:30", (845, 870)),  # past the end of the song
        ("1:30 to 1:19", (90, 79)),
        ("1:19 to 1:21", (79, 81)),  # shorter than a part can be
    ],
)
async def test_a_part_the_message_does_not_carry_is_asked_about(monkeypatch, text, part):
    _thread(monkeypatch, _said(text))
    result = await _gate(_Db(_song()), _manifest("a", "b"), _part(*part))
    assert result.plan.song_range_question is not None
    assert result.typed_range is None


async def test_a_part_no_clip_fits_is_asked_about(monkeypatch):
    _thread(monkeypatch, _said("Cut my first clip from 0:05 to 0:20"))
    result = await _gate(_Db(_song()), _manifest("a", "b"), _part(5, 20))
    assert result.plan.song_range_question is not None


async def test_a_part_that_contradicts_a_sure_clip_is_asked_about(monkeypatch):
    _thread(monkeypatch, _said(MESSAGE))
    item = _item(
        _alignment(_conf("sure", 20.0), _take("b", (150.0, 0.6), (84.0, 0.55))), analysis=SONG
    )
    result = await _gate(_Db(item), _manifest("sure", "b"), _part())
    assert result.plan.song_range_question is not None


@pytest.mark.parametrize(
    "later",
    [
        _said(None, "song_range_set", start_s=None, end_s=None),
        _said("the whole song", song_range={"question_id": "q1", "start_s": None, "end_s": None}),
        _range_asked(GEN - 1),
    ],
    ids=["set-or-cleared", "card-answer", "asked-again"],
)
def test_a_later_answer_beats_an_older_message(later):
    assert typed_song_range([_said(MESSAGE)], 200.0, CHOSEN) == PART
    assert typed_song_range([_said(MESSAGE), later], 200.0, CHOSEN) is None


def test_a_later_message_without_times_keeps_the_part():
    events = [_said(MESSAGE), ("assistant", {"turn_value": "still checking"}), _said("ok, go")]
    assert typed_song_range(events, 200.0, CHOSEN) == PART


def test_a_later_clip_time_keeps_the_part():
    events = [_said(MESSAGE), _said("and cut the first clip at 0:05")]
    assert typed_song_range(events, 200.0, CHOSEN) == PART
    assert typed_song_range(events, 200.0, None) is None


@pytest.mark.parametrize("bad", ["1:19-1:30", {"start_s": 79}, {"start_s": "x", "end_s": 1}, []])
def test_a_malformed_part_reads_as_none(bad):
    assert _parsed(song_part=bad).song_part is None


def test_the_models_part_reaches_the_gate_and_adds_nothing_when_unused():
    strategy = _parsed(song_sync="lipsync", song_part={"start_s": 79, "end_s": 90})
    assert strategy.song_part == CHOSEN
    assert "song_part" not in _parsed(song_sync="lipsync").model_dump(mode="json")


def test_the_model_is_told_about_the_field(monkeypatch):
    assert "song_part" in MODEL_HIDDEN
    taught = _render(_song_input())
    assert "`song_part`" in taught
    monkeypatch.setattr(settings, "song_range_from_message_enabled", False)
    assert "song_part" not in _render(_song_input())
    assert "song_part" not in _render(_input())


async def test_an_answered_order_still_uses_the_part(monkeypatch):
    first = _item(
        _alignment(_take("a", (145.0, 0.6), (80.0, 0.55)), _take("b", (84.0, 0.3))), analysis=SONG
    )
    _thread(monkeypatch, _said(MESSAGE))
    asked = (await _gate(_Db(first), _manifest("a", "b"), _part())).plan
    assert asked is not None and asked.song_order_question is not None
    question = asked.song_order_question
    answer = {"question_id": question.question_id, "ordered_media_ids": ["a", "b"]}
    _thread(
        monkeypatch,
        _said(MESSAGE),
        ("assistant", {"song_order_question": question.model_dump(mode="json")}),
        _said("My order", song_order=answer),
    )
    result = await _gate(_Db(first), _manifest("a", "b"), _part())
    assert result.plan is None
    assert result.typed_range == PART
    placed = [row["delta_s"] for row in result.resolved_takes if row["delta_s"] is not None]
    assert placed and all(76.0 <= delta <= 93.0 for delta in placed)


async def test_the_draft_says_it_and_carries_the_part(monkeypatch):
    _patch_policy(monkeypatch)
    monkeypatch.setattr(
        planner,
        "_song_order_gate",
        AsyncMock(return_value=planner._SongGateResult(typed_range=PART, song_generation=GEN)),
    )
    proposal = _propose()
    proposal = proposal.model_copy(
        update={"strategy": proposal.strategy.model_copy(update={"song_part": CHOSEN})}
    )
    planned = await _call(_Db(_song()), proposal)
    assert planned.typed_song_part == (PART, GEN)
    assert "I matched your clips to 1:19–1:30 of your song." in planned.policy_notices
    draft = json.dumps(planned.plan.model_dump(mode="json"), ensure_ascii=False)
    assert "1:19–1:30" in draft
    assert "song_part" not in draft


def _stored(*, generation=GEN, current=(None, None), part=(PART, GEN)):
    item = SimpleNamespace(
        song_gcs_path="songs/x.mp3",
        song_generation=generation,
        song_range_start_s=current[0],
        song_range_end_s=current[1],
    )
    thread = SimpleNamespace(state={"media": [{"role": "song"}, {"role": "clip"}]})
    _store_typed_song_part(thread, item, SimpleNamespace(typed_song_part=part))
    return (item.song_range_start_s, item.song_range_end_s), thread.state["media"][0]


def test_the_render_reads_the_same_part():
    stored, entry = _stored()
    assert stored == (79.0, 90.0)
    assert entry["song_range"] == {"start_s": 79.0, "end_s": 90.0}


async def test_the_draft_that_used_the_part_stores_it(monkeypatch):
    """A whole turn on Postgres: the committed draft leaves the part on the item."""
    monkeypatch.setattr(settings, "kria_runtime_v2_enabled", True)
    monkeypatch.setattr(settings, "main_creator_agent_enabled", True)
    user_id, thread_id, _session = _seed_runtime_project()
    with sync_session() as db:
        item_id = db.get(CreationThread, thread_id).active_plan_item_id
        item = db.get(PlanItem, item_id)
        item.song_gcs_path, item.song_generation = "songs/x.mp3", GEN
        db.commit()

    async def _planned(*_args, **_kwargs):
        return PlannedKriaTurn(
            plan=_talking_plan(),
            manifest_hash="a" * 64,
            context_hash="b" * 64,
            typed_song_part=(PART, GEN),
        )

    monkeypatch.setattr("app.tasks.kria_runtime._plan_with_live_agent", _planned)
    accepted = await _submit(user_id, thread_id, MESSAGE, 2)
    result = await asyncio.to_thread(run_kria_turn.run, accepted.turn_id)
    await async_engine.dispose()
    assert result["status"] == "awaiting_approval"
    with sync_session() as db:
        item = db.get(PlanItem, item_id)
        assert (item.song_range_start_s, item.song_range_end_s) == (79.0, 90.0)


def test_a_replaced_song_a_newer_range_or_no_part_store_nothing():
    assert _stored(generation=GEN + 1)[0] == (None, None)
    assert _stored(current=(10.0, 40.0))[0] == (10.0, 40.0)
    assert _stored(part=None)[0] == (None, None)


async def test_the_switch_off_asks_as_before(monkeypatch):
    monkeypatch.setattr(settings, "song_range_from_message_enabled", False)
    _thread(monkeypatch, _said(MESSAGE))
    result = await _gate(_Db(_song()), _manifest("a", "b"), _part())
    assert result.plan.song_range_question is not None
