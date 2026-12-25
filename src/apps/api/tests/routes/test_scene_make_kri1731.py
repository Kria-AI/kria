"""KRI-1731: what a scene is made from, through the real routes on real Postgres.

The proposer and the designer are the real agents with the provider replayed (hand-written
answers, not recorded model output); the scene operation, its render task, the frame check and
the draft are real (the renderer is the FFmpeg ink stand-in). Driver:
``tests/kria/scene_set_chain.py``.

Failure list (written before the code; each row names its test below).

The edit's look (the designer used the default ``SceneLook`` for every scene):

  L1  a Talking edit whose captions are in her own face and colours: the first design gets that
      face, her caption ink and, while her captions light the spoken word, that colour as the
      accent.
  L2  she changed her caption colours in the editor and has not saved: the draft wins, as it
      does for every chat turn.
  L3  a retry after a failed render designs in the look as it is now, not as it was.
  L4  Try again and Edit prompt design in the edit's look too.
  L5  a frame-check remake and the model-free fallback after it keep the first design's look:
      the fallback draws her words in her ink and face.
  L6  an untouched edit gets its captions' own defaults (TikTok Sans, white); a sentence caption
      lights no word, so it has no accent; a word caption lights its words lime, unless it sits
      in a caption box (the box turns the highlight off).
  L7  a face the scene menu cannot draw (TikTok Sans) is passed as the edit's face; the menu sets
      the scene in Inter with no refusal and no extra paid turn.
  L8  a caption colour that is not ``#RRGGBB`` is ignored: the make never fails on it.
  L9  a dark caption ink gets a light background, so even the fallback needs no ink flip.
  L10 captions turned off: nothing on screen to match, so the default look.
  (Before the thread's first video there is no edit: the default look, unchanged by this.)

Room for a prompt of her own (an own prompt names no passage; it takes the first free
sentence, and two made at once both took the same one, so the second failed to place):

  O1  two own prompts of one set made at once take two different sentences on their first
      attempts (the first made, the first free sentence) and both are placed: no failed row, two
      designs.
  O2  the same whichever of the two the phone sends first.
  O3  an own prompt made while a picked idea is still being made keeps clear of the idea's
      window.
  O4  own prompts made one after another while the earlier ones still render each take the next
      free sentence.
  O5  a failed own row holds no sentence; its retry takes the next free one.
  O6  (from review) the order is when they are made, not where the rows sit: retrying the later
      row first, or an own prompt in a set whose id sorts first made after one in another set,
      still lands on another sentence.
  O7  with every free sentence held, another own prompt is refused ``no_room`` before any
      design, and can be tried again.
  O8  (from review) a request lost after its design was paid for: another own prompt made
      meanwhile keeps clear of the lost one's window, and the repeat places the lost one where
      its design was made for.

Whose prompt it is (a designer not told that a prompt is Kria's line cites it for a figure,
gets ``quote_not_found`` and pays one repair turn):

  P1  an idea line as Kria wrote it: the designer is told the prompt is Kria's.
  P2  her edited line and her own prompt: the designer is told the prompt is hers.
  P3  a remake after a failed frame look is told the same.
  (P4, the server gate itself, and P5, the prompt version, are in
  ``tests/evals/test_scene_designer_evals.py``.)
"""

from __future__ import annotations

import asyncio
import copy
import threading
import uuid

import pytest
from sqlalchemy import select

from app.agents._runtime import TransientError
from app.database import sync_session
from app.kria import scene_backend, scene_set
from app.models import CreationThread, CreatorEditDraft, Job
from app.pipeline.scene_design_rules import STYLE_FONTS
from app.services.client_protocol import clear_request_context
from app.services.scene_set_open import open_server_set
from tests.kria import scene_change_chain as cc
from tests.kria import scene_set_chain as chain
from tests.services.scene_harness import ink_renderer, require_test_database

require_test_database()

# Each test leaves several connections open; four xdist workers share 100.
pytestmark = pytest.mark.usefixtures("release_abandoned_db_connections")

OWN_A = chain.OWN_PROMPT
OWN = {
    OWN_A: "Our team",
    "Our home ground": "Our ground",
    "Our away kit": "Away kit",
    "Our bus ride": "Bus ride",
    "Our fans": "Our fans",
}
IDEA_0 = chain.IDEAS["ideas"][0]["shows"]
EDITED_2 = "A big 12 and the 40 shots I took"
DEFAULT_LOOK = {"font": "Inter", "ink": "#F4EFE6", "accent": None, "background": None}
# Her captions: Inter (a face the scene menu draws), yellow, the spoken word lit red.
HER_CAPTIONS = {
    "voiceover_caption_font": "Inter",
    "caption_text_color": "#FFD400",
    "caption_highlight_color": "#E53935",
    "caption_editor_style": {"highlight_spoken_word": True},
}
HER_LOOK = {"font": "Inter", "ink": "#FFD400", "accent": "#E53935", "background": None}


@pytest.fixture
def world(monkeypatch):  # noqa: ANN001, ANN201
    built = chain.seed(monkeypatch)
    for prompt, line in OWN.items():
        built.replay.designs[prompt] = chain.scene_answer(line)
    built.replay.remakes = {p: _redesigned(a) for p, a in built.replay.designs.items()}
    yield built
    scene_backend.register_backend(None)
    clear_request_context()


def _redesigned(answer: dict) -> dict:
    scene = {**answer["scene"], "background": {"type": "solid", "color": "#101820"}}
    return {**answer, "scene": scene}


async def _opened(world, *, picks=(), own=()):  # noqa: ANN001, ANN202
    """The server's set for the finished video, answered with ``picks`` (idea index, prompt)."""
    chain.video_made(world)
    assert open_server_set(world.thread_id) == "opened"
    set_id = scene_set.server_set_id(world.thread_id, chain.GENERATION)
    ideas = (await chain.open_set(world, set_id)).scenes
    view = await chain.pick(
        world, set_id, picks=[(uuid.UUID(ideas[i].id), p) for i, p in picks], own=own
    )
    return set_id, view


def _row(view, scene_id):  # noqa: ANN001, ANN202
    return next(s for s in view.scenes if s.id == str(scene_id))


def _making(view, *, own: bool) -> list:  # noqa: ANN001
    return [s for s in view.scenes if s.state == "making" and s.own == own]


def _replace_variant(world, **values):  # noqa: ANN001, ANN003, ANN202
    with sync_session() as db:
        job = db.get(Job, world.job_id, with_for_update=True)
        plan = dict(job.assembly_plan)
        plan["variants"] = [{**plan["variants"][0], **values}]
        job.assembly_plan = plan
        db.commit()


def _set_row(world, scene_id, **values):  # noqa: ANN001, ANN003, ANN202
    set_id = str(scene_set.server_set_id(world.thread_id, chain.GENERATION))
    with sync_session() as db:
        thread = db.get(CreationThread, world.thread_id, with_for_update=True)
        sets = copy.deepcopy(thread.state[scene_set.STATE_KEY])
        for row in sets[set_id]["scenes"]:
            if row["id"] == str(scene_id):
                row.update(values)
        thread.state = {**thread.state, scene_set.STATE_KEY: sets}
        db.commit()


def _draft_caption_meta(world, **meta):  # noqa: ANN001, ANN003, ANN202
    """Her unsaved caption change, as the editor's draft head holds it."""
    with sync_session() as db:
        draft = db.scalar(
            select(CreatorEditDraft)
            .where(CreatorEditDraft.item_id == world.item_id, CreatorEditDraft.is_head.is_(True))
            .with_for_update()
        )
        snapshot = copy.deepcopy(draft.snapshot_json)
        snapshot["editor_payload"]["caption_meta"] = meta
        draft.snapshot_json = snapshot
        db.commit()


def _look(payload: dict) -> dict:
    look = dict(payload["look"])
    look.pop("fonts")
    return look


class Hold:
    """Holds the first design of ``prompt`` until released, so that make is still in flight (its
    paid design running) while the test makes another."""

    def __init__(self, world, prompt: str) -> None:  # noqa: ANN001
        self.entered, self.release = threading.Event(), threading.Event()

        def hold(payload):  # noqa: ANN001, ANN202
            if payload["untrusted"]["prompt"] == prompt and not self.entered.is_set():
                self.entered.set()
                assert self.release.wait(10), "the test never released the design"

        world.replay.on_design = hold

    async def started(self) -> None:
        while not self.entered.is_set():
            await asyncio.sleep(0.01)


async def _settled(world, set_id, row_id, render=None):  # noqa: ANN001, ANN202
    """The phone polls the make route and the worker renders what is pending, until it settles."""
    for _ in range(8):
        row = _row(await chain.make(world, set_id, row_id), row_id)
        if row.state != "making":
            return row
        chain.render_pending(world, render=render)
    raise AssertionError("the make never settled")


async def _place_all(world, set_id, rows):  # noqa: ANN001, ANN202
    chain.render_pending(world)
    placed = [_row(await chain.make(world, set_id, r.id), r.id) for r in rows]
    assert [(p.state, p.error_code) for p in placed] == [("ready", None)] * len(rows)
    return sorted([c["start_s"], c["end_s"]] for c in chain.scene_cards(world))


# ── the edit's look ──────────────────────────────────────────────────────────────


async def test_l1_a_scene_is_designed_in_the_edits_caption_face_and_colours(world):
    _replace_variant(world, **HER_CAPTIONS)
    set_id, view = await _opened(world, picks=[(0, None)])
    (row,) = _making(view, own=False)

    await chain.make(world, set_id, row.id)

    (payload,) = world.replay.designer_payloads
    assert _look(payload) == HER_LOOK
    assert payload["look"]["fonts"] == ["Inter", *STYLE_FONTS], (
        "her caption face first, then the styles' faces"
    )


async def test_l3_a_retry_designs_in_the_look_as_it_is_now(world):
    _replace_variant(world, **HER_CAPTIONS)
    set_id, view = await _opened(world, picks=[(0, None)])
    (row,) = _making(view, own=False)
    await chain.make(world, set_id, row.id)

    def broken(doc, out_path, **_):  # noqa: ANN001, ANN003, ANN202
        raise RuntimeError("renderer crashed")

    chain.render_pending(world, render=broken)
    assert _row(await chain.make(world, set_id, row.id), row.id).state == "failed"
    _replace_variant(world, caption_text_color="#7CF2FF")

    retried = _row(await chain.make(world, set_id, row.id), row.id)

    assert retried.state == "making"
    first, retry = world.replay.designer_payloads
    assert _look(first)["ink"] == "#FFD400" and _look(retry)["ink"] == "#7CF2FF"


@pytest.mark.parametrize("kind", ["again", "prompt"])
async def test_l2_l4_try_again_and_edit_prompt_design_in_the_drafts_look(world, kind):
    _replace_variant(world, **HER_CAPTIONS)
    _set_id, (scene,) = await cc.placed(world, picks=[(0, None)])
    _draft_caption_meta(
        world, color="#7CF2FF", highlight_color="#FF5A1F", font="TikTok Sans", font_set=True
    )
    body = {"kind": kind, "operation_id": scene.operation_id}
    if kind == "prompt":
        body["prompt"] = "Our home ground"

    await cc.change(world, scene.placement_id, uuid.uuid4(), **body)

    first, changed = world.replay.designer_payloads
    assert _look(first) == HER_LOOK
    assert _look(changed) == {
        **HER_LOOK,
        "font": "TikTok Sans",
        "ink": "#7CF2FF",
        "accent": "#FF5A1F",
    }, "her unsaved caption change wins"


async def test_l5_a_remake_and_the_fallback_keep_her_look(world):
    _replace_variant(world, **HER_CAPTIONS)
    set_id, view = await _opened(world, picks=[(0, None)])
    (row,) = _making(view, own=False)

    done = await _settled(world, set_id, row.id, ink_renderer("blank", "blank"))

    assert (done.state, done.frames) == ("ready", "fallback")
    first, remake = world.replay.designer_payloads
    assert "repair" in remake and _look(remake) == _look(first) == HER_LOOK
    fallback = chain.operations(world)[-1].scene_doc
    texts = [n for n in fallback["nodes"] if n["type"] == "text"]
    assert texts and {(n["color"], n["font"]) for n in texts} == {("#FFD400", "Inter")}
    (rule,) = [n for n in fallback["nodes"] if n["type"] == "line"]
    assert rule["color"] == "#E53935", "her accent marks the fallback once"


@pytest.mark.parametrize(
    ("captions", "look"),
    [
        ({}, {"font": "TikTok Sans", "ink": "#FFFFFF", "accent": None, "background": None}),
        (
            {"voiceover_caption_style": "word"},
            {"font": "TikTok Sans", "ink": "#FFFFFF", "accent": "#84CC16", "background": None},
        ),
        (
            {
                "voiceover_caption_style": "word",
                "caption_shape": {"version": 1, "box": "#000000"},
            },
            {"font": "TikTok Sans", "ink": "#FFFFFF", "accent": None, "background": None},
        ),
        (
            {"caption_text_color": "yellow", "caption_highlight_color": "#E53935AA"},
            {"font": "TikTok Sans", "ink": "#FFFFFF", "accent": None, "background": None},
        ),
        (
            {"caption_text_color": "#111111"},
            {"font": "TikTok Sans", "ink": "#111111", "accent": None, "background": "#F4EFE6"},
        ),
        ({**HER_CAPTIONS, "captions_enabled": False}, DEFAULT_LOOK),
    ],
    ids=[
        "l6_untouched",
        "l6_word_captions",
        "l6_boxed_word_captions",
        "l8_not_hex",
        "l9_dark_ink",
        "l10_captions_off",
    ],
)
async def test_l6_to_l10_the_look_her_captions_give(world, captions, look):
    _replace_variant(world, **captions)
    set_id, view = await _opened(world, picks=[(0, None)])
    (row,) = _making(view, own=False)

    made = _row(await chain.make(world, set_id, row.id), row.id)

    assert made.state == "making" and made.operation_id is not None
    (payload,) = world.replay.designer_payloads
    assert _look(payload) == look
    # L7: the menu draws Inter and the style faces; a face it cannot draw is never a refusal
    # or an extra turn.
    assert payload["look"]["fonts"] == ["Inter", *STYLE_FONTS]
    (operation,) = chain.operations(world)
    texts = [n for n in operation.scene_doc["nodes"] if n["type"] == "text"]
    assert {n["font"] for n in texts} == {"Inter"}


# ── room for a prompt of her own ─────────────────────────────────────────────────


@pytest.mark.parametrize("first", [0, 1], ids=["o1_first_row_first", "o2_second_row_first"])
async def test_o1_o2_two_own_prompts_made_at_once_take_two_sentences(world, first):
    set_id, view = await _opened(world, own=[OWN_A, "Our home ground"])
    rows = _making(view, own=True)
    held, other = rows[first], rows[1 - first]
    hold = Hold(world, held.prompt)

    in_flight = asyncio.create_task(chain.make(world, set_id, held.id))
    await hold.started()
    made_other = _row(await chain.make(world, set_id, other.id), other.id)
    hold.release.set()
    made_held = _row(await in_flight, held.id)

    assert (made_held.start_s, made_held.length_s) == (2.6, 3.0), "the first made"
    assert (made_other.start_s, made_other.length_s) == (6.2, 3.0), "the next free sentence"
    assert await _place_all(world, set_id, rows) == [[2.6, 5.6], [6.2, 9.2]]
    assert len(world.replay.designed_prompts()) == 2 and len(chain.operations(world)) == 2


async def test_o3_an_own_prompt_made_beside_an_idea_keeps_clear_of_its_window(world):
    set_id, view = await _opened(world, picks=[(0, None)], own=[OWN_A])
    (idea,) = _making(view, own=False)
    (own,) = _making(view, own=True)
    hold = Hold(world, idea.prompt)

    in_flight = asyncio.create_task(chain.make(world, set_id, idea.id))
    await hold.started()
    made_own = _row(await chain.make(world, set_id, own.id), own.id)
    hold.release.set()
    await in_flight

    assert (made_own.start_s, made_own.length_s) == (6.2, 3.0)
    assert await _place_all(world, set_id, [idea, own]) == [[2.6, 5.6], [6.2, 9.2]]


async def test_o4_o7_own_prompts_one_after_another_then_no_room(world):
    prompts = [OWN_A, "Our home ground", "Our away kit", "Our bus ride"]
    set_id, view = await _opened(world, own=prompts)
    rows = _making(view, own=True)

    made = [_row(await chain.make(world, set_id, r.id), r.id) for r in rows]

    assert [(m.start_s, m.length_s) for m in made] == [
        (2.6, 3.0),
        (6.2, 3.0),
        (9.8, 3.0),
        (13.4, 3.0),
    ]
    other_set = uuid.uuid4()
    await chain.open_set(world, other_set)
    (fifth,) = _making(await chain.pick(world, other_set, own=["Our fans"]), own=True)
    designs = len(world.replay.designer_payloads)
    refused = _row(await chain.make(world, other_set, fifth.id), fifth.id)
    assert (refused.state, refused.error_code, refused.retryable) == ("failed", "no_room", True)
    assert len(world.replay.designer_payloads) == designs, "no design for a scene with no room"
    assert await _place_all(world, set_id, rows) == [
        [2.6, 5.6],
        [6.2, 9.2],
        [9.8, 12.8],
        [13.4, 16.4],
    ]


async def test_o6_retrying_the_later_row_first_still_takes_another_sentence(world):
    set_id, view = await _opened(world, own=[OWN_A, "Our home ground"])
    first, second = _making(view, own=True)
    world.replay.design_error = TransientError("provider timed out")
    for row in (first, second):
        assert _row(await chain.make(world, set_id, row.id), row.id).state == "failed"
    world.replay.design_error = None
    hold = Hold(world, second.prompt)

    in_flight = asyncio.create_task(chain.make(world, set_id, second.id))
    await hold.started()
    made_first = _row(await chain.make(world, set_id, first.id), first.id)
    hold.release.set()
    made_second = _row(await in_flight, second.id)

    assert (made_second.start_s, made_first.start_s) == (2.6, 6.2)
    assert await _place_all(world, set_id, [first, second]) == [[2.6, 5.6], [6.2, 9.2]]


async def test_o6_an_own_prompt_in_a_set_that_sorts_first_made_second(world):
    late, early = (
        uuid.UUID("ffffffff-ffff-4fff-bfff-ffffffffffff"),
        uuid.UUID("00000000-0000-4000-8000-000000000001"),
    )
    chain.video_made(world)
    for set_id in (late, early):
        await chain.open_set(world, set_id)
    (y,) = _making(await chain.pick(world, late, own=["Our home ground"]), own=True)
    (x,) = _making(await chain.pick(world, early, own=[OWN_A]), own=True)
    hold = Hold(world, y.prompt)

    in_flight = asyncio.create_task(chain.make(world, late, y.id))
    await hold.started()
    made_x = _row(await chain.make(world, early, x.id), x.id)
    hold.release.set()
    made_y = _row(await in_flight, y.id)

    assert (made_y.start_s, made_x.start_s) == (2.6, 6.2)
    chain.render_pending(world)
    for set_id, row in ((late, y), (early, x)):
        placed = _row(await chain.make(world, set_id, row.id), row.id)
        assert (placed.state, placed.error_code) == ("ready", None)


async def test_o8_a_lost_request_keeps_its_window_and_others_keep_clear(world, monkeypatch):
    set_id, view = await _opened(world, own=[OWN_A, "Our home ground"])
    lost, other = _making(view, own=True)
    finish = scene_set.finish_make

    async def killed(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        raise RuntimeError("the request died after the design was paid for")

    monkeypatch.setattr(scene_set, "finish_make", killed)
    with pytest.raises(RuntimeError):
        await chain.make(world, set_id, lost.id)
    monkeypatch.setattr(scene_set, "finish_make", finish)
    (operation,) = chain.operations(world)

    made_other = _row(await chain.make(world, set_id, other.id), other.id)
    assert (made_other.start_s, made_other.length_s) == (6.2, 3.0), "clear of the lost one"
    _set_row(world, lost.id, lease_until="2000-01-01T00:00:00+00:00")
    repeat = _row(await chain.make(world, set_id, lost.id), lost.id)

    assert repeat.operation_id == str(operation.id), "the paid design is followed"
    assert (repeat.start_s, repeat.length_s) == (2.6, 3.0), "where it was designed for"
    assert len(world.replay.designed_prompts()) == 2
    assert await _place_all(world, set_id, [lost, other]) == [[2.6, 5.6], [6.2, 9.2]]


async def test_o5_a_failed_own_row_holds_no_sentence_and_its_retry_takes_the_next(world):
    set_id, view = await _opened(world, own=[OWN_A, "Our home ground"])
    first, second = _making(view, own=True)
    world.replay.design_error = TransientError("provider timed out")
    failed = _row(await chain.make(world, set_id, first.id), first.id)
    assert (failed.state, failed.error_code) == ("failed", "design_failed")
    world.replay.design_error = None

    made = _row(await chain.make(world, set_id, second.id), second.id)
    retried = _row(await chain.make(world, set_id, first.id), first.id)

    assert (made.start_s, made.length_s) == (2.6, 3.0), "a failed row holds no sentence"
    assert (retried.state, retried.start_s, retried.length_s) == ("making", 6.2, 3.0)
    assert await _place_all(world, set_id, [first, second]) == [[2.6, 5.6], [6.2, 9.2]]


# ── whose prompt it is ───────────────────────────────────────────────────────────


async def test_p1_p2_the_designer_is_told_whose_prompt_it_is(world):
    set_id, view = await _opened(world, picks=[(0, None), (2, EDITED_2)], own=[OWN_A])
    for row in [s for s in view.scenes if s.state == "making"]:
        await chain.make(world, set_id, row.id)

    told = {p["untrusted"]["prompt"]: p.get("prompt_by") for p in world.replay.designer_payloads}
    assert told == {IDEA_0: "kria", EDITED_2: "creator", OWN_A: "creator"}


async def test_p3_a_remake_is_told_whose_prompt_it_is(world):
    set_id, view = await _opened(world, picks=[(0, None)])
    (row,) = _making(view, own=False)

    done = await _settled(world, set_id, row.id, ink_renderer("blank"))

    assert (done.state, done.frames) == ("ready", "remade")
    first, remake = world.replay.designer_payloads
    assert "repair" in remake and first.get("prompt_by") == remake.get("prompt_by") == "kria"
