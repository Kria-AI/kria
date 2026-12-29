"""KRI-1934: a title the creator changed by hand in the editor is the title from then on.

TestFlight 2277, 2026-12-27, a Montage asked for with "Başlık Güzel Bir Gün olsun". She changed the
title to "Harika" in the editor and saved. "Başlığı mavi yap" made it blue but answered "Kısmen:
başlığı mavi yap ("Güzel Bir Gün") (Bu tam yazı bu taslakta yok)". Then "Videoyu baştan yeniden
yap", twice, and both new videos were titled "Güzel Bir Gün" again: a Save writes nothing to the
chat, so her words were in no message, in no requirement and in nothing the planner was given.

Failure modes, written before the code:

H1  A request about the title keeps the words the brief had, so the reply says "Partly" and names
    words that are no longer on the video, whether the model leaves the words out or repeats them.
H2  A remake whose brief still holds the old words draws them.
H3  A remake that starts fresh withdraws the title requirement, and the planner takes the old words
    from the chat (production).
H4  The next remake: the video now shows her words as Kria's own, nothing differs any more, and the
    old words come back from the chat (production did it twice).
H5  She has not saved yet (the open editor sends her words), or the Save is still rendering.
H6  Kria's own mistake is taken for her change: a title drawn shortened or misspelled, or written
    wrong by a chat edit, must still be "Partly".
H7  The newest words lose: new words asked in chat after the hand change, the old words asked for
    again, or words named in the remake message itself.
H8  After a remake that kept her words, chat refuses to change them ("wording you approved").
H9  A title she removed by hand comes back in a remake; or, once removed, she can't get one again.
H10 An undo in chat is taken for a change by hand.
H11 A title on several rows (a picked look, one word at a time) is read as its first row.
H12 A request about something else gains a line about the title, or is routed as a title request.
H13 Another text changed or added by hand (a clip label, a note) is taken for the title.
H14 Words approved on a wording card and then changed by hand: the remake is refused for not using
    the approved words, or uses them.
H15 She closes the remake's card and asks again.
H16 No video, no brief, or a video that can't be read: the turn is what it was before.
H17 Talking keeps no copy of the title it drew and marks its own first render "edited by the user":
    words Kria drew differently from the ask are taken for hers.
H18 A suggestion card sends the chat's last plan again, old title included, without the planner
    (`test_a_restated_plan_keeps_the_title_she_changed_by_hand` in `test_kria_pinned_kinds`).
H19 A chat edit of the title nobody saved is set aside by a remake whose card she closes: the video
    shows the older words again, and they are taken for a change by hand.
H20 Her title is longer than a request can hold, or makes its description too long, and the
    remake fails.
H21 The words of an illustrated intro (KRI-1741) are taken for her title.
H22 A later chat request that does not quote the old words loses to her hand edit: "put the
    original title back" / "eski başlığa dön" keeps "Harika", and after a hand deletion
    "add the title again" leaves the title out. The newer request must win.
H23 After a remake, a title Kria drew wrong is taken for her own title, so later plans
    rewrite the correct words to the typo and the receipt no longer says "Partly".
H24 Deleting one line of a multi-line title, leaving the other lines unchanged, is not
    seen as her edit, so the next remake brings the full old title back.
H25 A later request that only mentions the title, or asks to keep it, remake, recolour
    or enlarge it, is taken for a request to restore the old words. After a hand
    deletion, "no title" brings the deleted title back.
H26 On a Talking video, deleting the last line of a two-line title is missed, because
    Talking keeps no drawn copy and the remaining words look like a shortened title.
H27 An extractor that repeats the old title literal on an unrelated request is taken
    for a request to restore those words, so a remake or a title add plans them again.
H28 A fresh remake that restyles the title with a literal-less add is taken for a
    restore, so the old words replace her hand-changed title.
H29 Restoring the earlier title while that title requirement is still live is filed
    as a change, and the hand title stays because the change carries no new literal.
H30 A restored earlier title holds for one turn only: on the next remake, after the card
    is closed, her hand-changed title comes back over the words she asked for.

The only fakes are the models (the brief extractor, the copilot's JSON through its real parser, the
Main Creator's answer through its real one) and the render. `_by_hand` runs the Save's own
`prepare_editor_commit` with nothing told to the chat, as the app does.
"""

from __future__ import annotations

import copy
import json
import uuid
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio

from app.agents.edit_copilot import EditCopilotAgent
from app.config import settings
from app.database import engine as async_engine
from app.database import sync_session
from app.kria import planner
from app.kria.brief import BriefUpdate, CreativeBrief, bind_updates, start_fresh_updates
from app.kria.brief_binding import snapshot_media
from app.models import (
    CreationThread,
    CreationThreadEvent,
    CreativeBriefVersion,
    CreatorAgentExecution,
    CreatorAgentSession,
    CreatorAgentTurn,
    CreatorEditDraft,
    Job,
    PlanItem,
)
from app.routes import generative_jobs as gj
from app.services.creative_copy_decisions import media_digest
from app.services.kria_editor_undo import UNDO_OP
from app.tasks import kria_runtime
from tests.kria.test_chat_undo_postgres import PHONE, _build
from tests.kria.test_kri945_global_text_journey import Chat, _dismiss_card, _wire
from tests.kria.test_kri1660_intro_look_routes_e2e_postgres import ROUTES
from tests.kria.test_kri1660_intro_look_routes_e2e_postgres import _seed as _seed_route
from tests.kria.test_kri1736_first_render_title_ask_e2e_postgres import _approve_and_dispatch
from tests.routes._editor_save_matrix import guided_phone_job

WAS, NOW = "Weekend in Lisbon", "Harika"  # `guided_phone_job` draws WAS
ASKED = f'Make a montage. Title: "{WAS}"'
BLUE = "Başlığı mavi yap"
REMAKE = "Videoyu baştan yeniden yap"
TITLE = {"group": "title"}
TO_BLUE = {"op": "patch_text", "selector": TITLE, "patch": {"color": "#0A84FF"}}
OLD_WORDS = "Bu tam yazı bu taslakta yok"


@pytest.fixture(autouse=True)
def _flags(monkeypatch: pytest.MonkeyPatch) -> None:
    for key, value in {
        "kria_runtime_v2_enabled": True,
        "kria_runtime_v2_phone_enabled": True,
        "kria_runtime_v2_phone_user_ids": [],
        "kria_editor_state_turns_enabled": True,
        "main_creator_agent_enabled": True,
        "kria_creative_brief_enabled": True,
        "kria_brief_binding_enabled": True,
        "kria_plan_authority_enabled": True,
        "kria_ask_ledger_enabled": True,
        "kria_choice_questions_enabled": True,
        "kria_clip_understanding_enabled": False,
        "clip_intents_enabled": False,
        "kria_opening_title_options_enabled": False,
        "intro_scene_enabled": False,
        "guided_edit_capability_enabled": True,
        "phone_render_user_ids": [],
        "GENERATIVE_TIMELINE_EDITOR_ENABLED": True,
    }.items():
        monkeypatch.setattr(settings, key, value)
    monkeypatch.setattr(kria_runtime.execute_kria_approval, "apply_async", lambda **_kw: None)
    monkeypatch.setattr(kria_runtime.extract_kria_brief, "apply_async", lambda **_kw: None)
    monkeypatch.setattr(kria_runtime, "nudge_kria_observer", lambda *_: None)
    monkeypatch.setattr(kria_runtime, "enqueue_editor_commit_render", lambda *_a, **_k: None)


@pytest_asyncio.fixture(autouse=True)
async def _dispose_async_engine():
    yield
    await async_engine.dispose()


def _strategy(title: str | None = WAS) -> dict[str, Any]:
    shape = ROUTES["montage"]
    return {
        "direction": "native",
        "edit_format": "montage",
        "audio_strategy": "licensed_music",
        "pacing": "balanced",
        "rationale": "Her day.",
        "render_program": "native",
        "story_structure": ["Her day in order."],
        "target_duration_s": 12.0,
        "video_reuse_policy": "once",
        "optional_treatments": [],
        "selected_media_ids": [shape["media"]],
        **({"opening_title": title} if title else {}),
    }


def _event(db: Any, thread: CreationThread, role: str, content: str, **payload: Any) -> None:
    """An earlier message of the chat."""
    seen = db.query(CreationThreadEvent.sequence).filter_by(thread_id=thread.id).all()
    thread.revision = int(thread.revision) + 1
    db.add(
        CreationThreadEvent(
            thread_id=thread.id,
            sequence=max((row.sequence for row in seen), default=0) + 1,
            revision=thread.revision,
            role=role,
            event_type="user_message" if role == "user" else "assistant_response",
            content=content,
            payload=payload,
        )
    )


class Project:
    """A finished phone Montage titled WAS as she asked, the chat about it, and its editor."""

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        *,
        literal: str | None = WAS,
        titled: Callable[[dict[str, Any]], list[dict[str, Any]]] = lambda row: [row],
    ) -> None:
        """``titled``: the rows Kria drew the title in, from its plain row."""
        self.monkeypatch = monkeypatch
        self.user_id, self.thread_id, self.item_id, _ = _seed_route("montage")
        self.reads: dict[str, dict[str, Any]] = {}  # message -> what the extractor reads
        self.ops: dict[str, list[dict[str, Any]]] = {}  # message -> what the copilot answers
        self.seen: dict[str, Any] = {}
        self.chat = Chat(self.user_id, self.thread_id, _wire(monkeypatch))
        phone, saved, _ = guided_phone_job(monkeypatch)
        saved.update(render_status="ready", video_path="generative-jobs/test/output.mp4")
        for holder in (phone.assembly_plan["guided_story_execution_plan"], saved):
            holder["text_elements"] = [
                new
                for row in holder["text_elements"]
                for new in (titled(copy.deepcopy(row)) if row["id"] == "guided-title" else [row])
            ]
        drawn = WAS if any(r["id"] == "guided-title" for r in saved["text_elements"]) else None
        with sync_session() as db:
            thread = db.get(CreationThread, self.thread_id)
            item = db.get(PlanItem, self.item_id)
            session = db.get(CreatorAgentSession, thread.active_creator_agent_session_id)
            job = Job(
                id=phone.id,
                user_id=self.user_id,
                status="variants_ready",
                mode="content_plan",
                raw_storage_path="",
                content_plan_item_id=item.id,
                content_plan_ownership_epoch=0,
                all_candidates={
                    **phone.all_candidates,
                    "creator_strategy": _strategy(drawn),
                },
                assembly_plan=phone.assembly_plan,
            )
            db.add(job)
            db.flush()
            item.current_job_id = thread.active_job_id = session.target_job_id = job.id
            session.target_variant_id, session.target_generation_id = "guided_story", "first"
            brief = [
                {
                    "id": "r1",
                    "kind": "text",
                    "scope": "title",
                    "literal": literal,
                    "description": f"Title: {WAS}" if literal else "Add a title",
                }
            ]
            stored = CreativeBriefVersion(thread_id=self.thread_id, version=1, requirements=brief)
            if drawn:
                db.add(stored)
            _event(db, thread, "user", ASKED if literal else "Make a montage with a title")
            db.commit()
            self.job_id = job.id
        monkeypatch.setattr(planner, "_call_brief_extractor", self._extract)
        monkeypatch.setattr(EditCopilotAgent, "run", self._copilot)

    # -- the models ---------------------------------------------------------------------------

    async def _extract(self, inputs, *, prior_brief, **_kwargs):  # noqa: ANN001, ANN202
        message = inputs.agent_input.user_message
        read = self.reads.get(message, {})
        updates = [BriefUpdate(**row) for row in read.get("updates", [])]
        fold = start_fresh_updates if read.get("fresh") else bind_updates
        return SimpleNamespace(
            brief_updates=list(fold(prior_brief, updates)),
            request_scope=read.get("scope", "edit"),
            starts_fresh=bool(read.get("fresh")),
            clarification=None,
        )

    def _copilot(self, input: Any, **_: Any) -> Any:  # noqa: ANN401
        self.seen[input.utterance] = input
        raw = {
            "intent": "edit",
            "confidence": 0.95,
            "needs_clarification": False,
            "reply": "Tamam.",
            "ops": self.ops[input.utterance],
        }
        return EditCopilotAgent(object()).parse(json.dumps(raw), input)

    # -- the creator --------------------------------------------------------------------------

    async def say(self, message: str, *, ops=None, read=None, **kwargs: Any) -> Any:  # noqa: ANN401
        """An edit in place: ``read`` is the extractor's reading, ``ops`` the copilot's answer."""
        self.ops[message] = ops or []
        self.reads[message] = read or {}
        with _build(PHONE):
            return await self.chat.send(message, {}, **kwargs)

    async def remake(
        self, message: str = REMAKE, *, title: str | None = WAS, fresh: bool = True, updates=()
    ) -> Any:  # noqa: ANN401
        """A remake whose Main Creator writes ``title``, the words the chat still has."""
        self.reads[message] = {"scope": "rebuild", "fresh": fresh, "updates": list(updates)}
        answer = {
            "action": {
                "kind": "propose_strategy",
                "strategy": _strategy(title),
                "summary": f"A new montage that opens with “{title}”." if title else "A new one.",
            },
            "brief_updates": [],
            "delegates_all_choices": False,
            "starts_fresh": False,
        }
        return await self.chat.send(message, {"main_creator": answer})

    async def render(self) -> Job:
        """She approves the remake and its video is ready, titled as the plan says."""
        job = await _approve_and_dispatch(self.chat)
        title = job.all_candidates["creator_strategy"].get("opening_title")
        phone, saved, _ = guided_phone_job(self.monkeypatch)
        saved.update(render_status="ready", video_path="generative-jobs/test/output.mp4")
        with sync_session() as db:
            row = db.get(Job, job.id)
            plan = json.loads(json.dumps(phone.assembly_plan).replace(WAS, title or WAS))
            if not title:
                for holder in (plan["guided_story_execution_plan"], plan["variants"][0]):
                    holder["text_elements"] = [
                        r for r in holder["text_elements"] if r["id"] != "guided-title"
                    ]
            row.assembly_plan = {**row.assembly_plan, **plan}
            row.status = "variants_ready"
            thread = db.get(CreationThread, self.thread_id)
            session = db.get(CreatorAgentSession, thread.active_creator_agent_session_id)
            db.get(PlanItem, self.item_id).current_job_id = thread.active_job_id = row.id
            session.target_job_id = row.id
            session.target_variant_id, session.target_generation_id = "guided_story", "first"
            # What the phone's upload settles: the turn that asked for this render is done.
            turn_id = self.chat.turn_ids[-1]
            db.get(CreatorAgentTurn, turn_id).status = "completed"
            db.query(CreatorAgentExecution).filter_by(turn_id=turn_id).update(
                {"status": "completed"}
            )
            db.commit()
            self.job_id = row.id
        return job

    # -- the editor ---------------------------------------------------------------------------

    def rows(self) -> list[dict[str, Any]]:
        """What the editor shows: the chat's unsaved draft, else the saved video."""
        with sync_session() as db:
            job = db.get(Job, self.job_id)
            head = (
                db.query(CreatorEditDraft).filter_by(base_job_id=self.job_id, is_head=True).first()
            )
            payload = ((head.snapshot_json if head else None) or {}).get("editor_payload") or {}
            rows = payload.get("text_elements")
            return copy.deepcopy(rows or job.assembly_plan["variants"][0]["text_elements"])

    def generation(self) -> str:
        with sync_session() as db:
            return gj.variant_render_baseline(db.get(Job, self.job_id).assembly_plan["variants"][0])

    def state(self, rows: list[dict[str, Any]]) -> dict[str, Any]:
        """What the open editor sends with a message, nothing saved."""
        with sync_session() as db:
            head = (
                db.query(CreatorEditDraft).filter_by(base_job_id=self.job_id, is_head=True).first()
            )
            seen = {"draft_revision": head.draft_revision} if head else {}
        return {
            "base_generation": self.generation(),
            "client_state_id": f"s-{uuid.uuid4().hex[:6]}",
            "lanes": {"remove_music": False, "text_elements": rows},
            **seen,
        }

    def save(self, rows: list[dict[str, Any]], *, status: str = "ready") -> None:
        """She taps Save on ``rows``: the Save's own commit, and nothing said to the chat."""
        with sync_session() as db:
            job = db.get(Job, self.job_id)
            scratch = SimpleNamespace(
                **{key: getattr(job, key) for key in ("id", "user_id", "status", "current_phase")},
                mode=job.mode,
                all_candidates=copy.deepcopy(job.all_candidates),
                assembly_plan=copy.deepcopy(job.assembly_plan),
            )
            current = gj._guided_v2_revision(scratch, scratch.assembly_plan["variants"][0])
            body = {
                "base_generation": self.generation(),
                "guided_revision_number": current["revision_number"],
                "text_elements": rows,
            }
            gj.prepare_editor_commit(
                scratch, "guided_story", gj.EditorCommitRequest.model_validate(body)
            )
            saved = scratch.assembly_plan["variants"][0]
            saved["render_status"] = status
            job.assembly_plan = scratch.assembly_plan
            db.query(CreatorAgentSession).filter(
                CreatorAgentSession.target_job_id == self.job_id
            ).update({"target_generation_id": gj.variant_render_baseline(saved)})
            db.commit()

    # -- what she sees ------------------------------------------------------------------------

    def title(self) -> dict[str, Any] | None:
        return next((r for r in self.rows() if r["id"] == "guided-title"), None)

    def brief(self) -> CreativeBrief:
        return self.chat.brief()

    @property
    def planned_title(self) -> str | None:
        assert self.chat.replies[-1].event_type == "draft_applied", self.chat.replies[-1].content
        return self.chat.strategy.get("opening_title")


def _retitled(rows: list[dict[str, Any]], text: str) -> list[dict[str, Any]]:
    return [{**row, "text": text} if row["id"] == "guided-title" else row for row in rows]


def _reading(literal: str | None = None) -> dict[str, Any]:
    """ "Başlığı mavi yap" as production's extractor read it: a change of the title requirement."""
    change = {
        "operation": "change",
        "target_requirement_id": "r1",
        "description": BLUE[0].lower() + BLUE[1:],
        **({"literal": literal} if literal else {}),
    }
    return {"updates": [change]}


def _reading_new(literal: str) -> dict[str, Any]:
    """The title ask when the brief has none left (a remake that started fresh withdrew it)."""
    ask = {"operation": "add", "kind": "text", "scope": "title", "literal": literal}
    return {"updates": [{**ask, "description": f'Başlık "{literal}" olsun'}]}


@pytest.fixture
def project(monkeypatch: pytest.MonkeyPatch) -> Project:
    return Project(monkeypatch)


# ------------------------------------------------------------------ the two turns


@pytest.mark.asyncio
@pytest.mark.parametrize("literal", [None, WAS], ids=["words_left_out", "old_words_repeated"])
@pytest.mark.parametrize("saved", [True, False], ids=["saved", "not_saved"])
async def test_making_it_blue_is_done_and_names_no_old_words(
    project: Project, saved: bool, literal: str | None
) -> None:
    """H1 + H5."""
    rows = _retitled(project.rows(), NOW)
    state = {}
    if saved:
        project.save(rows)
    else:
        state = {"editor_state": project.state(rows)}
    reply = await project.say(BLUE, ops=[TO_BLUE], read=_reading(literal), **state)

    assert reply.event_type == "draft_applied", reply.content
    assert (project.title()["text"], project.title()["color"]) == (NOW, "#0A84FF")
    assert WAS not in reply.content and OLD_WORDS not in reply.content, reply.content
    assert "Kısmen" not in reply.content and "Partly" not in reply.content, reply.content
    receipts = reply.payload["requirement_receipts"]
    assert [r["status"] for r in receipts] == ["met"], receipts


@pytest.mark.asyncio
@pytest.mark.parametrize("fresh", [True, False], ids=["starts_fresh", "keeps_the_brief"])
@pytest.mark.parametrize("asked_blue", [True, False])
async def test_two_remakes_in_a_row_keep_her_words(
    project: Project, fresh: bool, asked_blue: bool
) -> None:
    """H2 + H3 + H4: every remake opens with her words, and so does the plan she reads."""
    project.save(_retitled(project.rows(), NOW))
    if asked_blue:
        await project.say(BLUE, ops=[TO_BLUE], read=_reading())
    for number in (1, 2):
        reply = await project.remake(fresh=fresh)
        assert project.planned_title == NOW, number
        assert WAS not in reply.content, (number, reply.content)
        job = await project.render()
        assert job.all_candidates["creator_strategy"]["opening_title"] == NOW, number
        assert project.title()["text"] == NOW


# ------------------------------------------------------------------ the rest of the list


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["ready", "rendering"])
async def test_a_remake_right_after_the_save_or_before_it_keeps_her_words(
    project: Project, status: str
) -> None:
    """H5: the Save is still rendering, or the words are only in the open editor."""
    rows = _retitled(project.rows(), NOW)
    if status == "ready":
        await project.say(BLUE, ops=[TO_BLUE], editor_state=project.state(rows))
    else:
        project.save(rows, status=status)
    await project.remake()
    assert project.planned_title == NOW


@pytest.mark.asyncio
async def test_a_title_kria_drew_wrong_is_still_partly_and_still_asked_for(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """H6: the video says "Weekend in Lisbon", she asked for "Weekend in Lisboa". Nobody typed
    it by hand, even though she saved another change."""
    asked = "Weekend in Lisboa"
    project = Project(monkeypatch, literal=asked)
    rows = project.rows()
    project.save(
        [{**row, "color": "#FF0000"} if row["id"] != "guided-title" else row for row in rows]
    )
    reply = await project.say(BLUE, ops=[TO_BLUE], read=_reading())
    assert "Partly" in reply.content and asked in reply.content, reply.content
    assert {req.literal for req in project.brief().live()} == {asked}


@pytest.mark.asyncio
async def test_a_title_chat_wrote_wrong_is_not_taken_for_hers(project: Project) -> None:
    """H6: she asked chat for "Harika Gün" and it wrote "Harika Gn"."""
    asked = "Harika Gün"
    ask = f'Başlığı "{asked}" yap'
    wrong = {"op": "rewrite_text", "selector": TITLE, "text": "Harika Gn"}
    await project.say(ask, ops=[wrong], read=_reading(asked))
    assert project.title()["text"] == "Harika Gn"
    reply = await project.say(BLUE, ops=[TO_BLUE], read=_reading())
    assert asked in reply.content and "Partly" in reply.content, reply.content
    await project.remake(title=asked)
    assert project.planned_title == asked


@pytest.mark.asyncio
async def test_words_asked_in_chat_after_the_hand_change_win(project: Project) -> None:
    """H7 + H8: chat may change her words, back to the old ones too, and a remake keeps the last."""
    project.save(_retitled(project.rows(), NOW))
    for words in ("Selam", WAS):
        ask = f'Başlığı "{words}" yap'
        op = {"op": "rewrite_text", "selector": TITLE, "text": words}
        reply = await project.say(ask, ops=[op], read=_reading(words))
        assert project.title()["text"] == words, reply.content
        assert [r["status"] for r in reply.payload["requirement_receipts"]] == ["met"]
    await project.remake(title=WAS)
    assert project.planned_title == WAS


@pytest.mark.asyncio
async def test_words_named_in_the_remake_win_even_the_old_ones(project: Project) -> None:
    """H7 + H15: she asks for the old words again; closing that card and asking again keeps them."""
    project.save(_retitled(project.rows(), NOW))
    await project.remake(f'Baştan yap, başlık "{WAS}" olsun')
    assert project.planned_title == WAS
    await _dismiss_card(project.chat)
    await project.remake()
    assert project.planned_title == WAS
    await project.render()
    project.save(_retitled(project.rows(), NOW))  # and by hand once more, on the new video
    await project.remake()
    assert project.planned_title == NOW


@pytest.mark.asyncio
async def test_closing_the_card_and_asking_again_keeps_her_words(project: Project) -> None:
    """H15."""
    project.save(_retitled(project.rows(), NOW))
    for _ in range(2):
        await project.remake()
        assert project.planned_title == NOW
        await _dismiss_card(project.chat)


@pytest.mark.asyncio
@pytest.mark.parametrize(("length", "kept"), [(200, True), (201, False), (280, False)])
async def test_a_very_long_title_never_fails_the_remake(
    monkeypatch: pytest.MonkeyPatch, length: int, kept: bool
) -> None:
    """H20: one no title ask can hold is planned as before."""
    project = Project(monkeypatch)
    with sync_session() as db:
        stored = db.query(CreativeBriefVersion).filter_by(thread_id=project.thread_id).one()
        [asked] = stored.requirements
        described = f"Title: {WAS}, " + "large and calm " * 17
        stored.requirements = [{**asked, "description": described.strip()}]
        db.commit()
    words = ("Harika " * 40)[:length].strip().ljust(length, "!")
    project.save(_retitled(project.rows(), words))
    reply = await project.remake(fresh=False)
    assert reply.event_type == "draft_applied", reply.content
    assert project.planned_title == (words if kept else WAS)


@pytest.mark.asyncio
@pytest.mark.parametrize("then", ["ask_again", "recolour_and_save"])
async def test_a_chat_edit_set_aside_by_a_remake_is_no_change_by_hand(
    project: Project, then: str
) -> None:
    """H19: the older words are on the video because Kria's own edit was never saved."""
    op = {"op": "rewrite_text", "selector": TITLE, "text": "Selam"}
    await project.say('Başlığı "Selam" yap', ops=[op], read=_reading("Selam"))
    await project.remake(title="Selam")
    await _dismiss_card(project.chat)
    assert project.title()["text"] == WAS
    if then == "recolour_and_save":
        await project.say(BLUE, ops=[TO_BLUE], read=_reading())
        project.save(project.rows())
    reply = await project.remake(title="Selam")
    assert project.planned_title == "Selam", reply.content
    assert "hand_title" not in reply.payload


@pytest.mark.asyncio
async def test_chat_can_still_change_her_words_after_a_remake(project: Project) -> None:
    """H8: keeping them was no approval of a wording."""
    project.save(_retitled(project.rows(), NOW))
    await project.remake()
    await project.render()
    op = {"op": "rewrite_text", "selector": TITLE, "text": "Selam"}
    reply = await project.say('Başlığı "Selam" yap', ops=[op], read=_reading_new("Selam"))
    assert reply.event_type == "draft_applied", reply.content
    assert project.title()["text"] == "Selam"
    await project.remake("Bir daha baştan yap")  # the chat's oldest words again
    assert project.planned_title == "Selam"


@pytest.mark.asyncio
async def test_a_title_removed_by_hand_stays_out_until_she_asks_for_one(project: Project) -> None:
    """H9."""
    project.save([row for row in project.rows() if row["id"] != "guided-title"])
    for fresh in (True, False):
        reply = await project.remake(fresh=fresh)
        assert project.planned_title is None
        assert project.chat.strategy["omitted_copy_targets"] == ["opening_title"]
        assert WAS not in reply.content, reply.content
        await project.render()
        assert project.title() is None
    again = await project.remake(f'Baştan yap, başlık "{WAS}" olsun')
    assert project.planned_title == WAS, again.content


@pytest.mark.asyncio
@pytest.mark.parametrize("title_stays", [True, False])
async def test_the_words_of_an_illustrated_intro_are_not_the_title(
    project: Project, title_stays: bool
) -> None:
    """H21: the intro's rows look like a title's, but they belong to the moment."""
    project.save([r for r in project.rows() if title_stays or r["id"] != "guided-title"])
    texts = {"title": "Lizbon", "stars": "★★★★★"}
    ids = {name: f"intro-0123456789ab-{name}" for name in texts}
    refs = {name: {"lane": "text_elements", "row_id": row_id} for name, row_id in ids.items()}
    children = [{"id": name, "role": "text", "ref": ref} for name, ref in refs.items()]
    with sync_session() as db:
        job = db.get(Job, project.job_id)
        plan = copy.deepcopy(job.assembly_plan)
        [shown] = plan["variants"]
        look = {"role": "generative_intro", "position": "custom", "start_s": 0.0, "end_s": 3.0}
        shown["text_elements"] += [
            {"id": ids[n], "text": text, **look} for n, text in texts.items()
        ]
        shown["effect_groups"] = [
            {"id": "intro-0123456789ab", "version": 1, "kind": "illustrated_title"}
            | {"children": [{"id": "picture", "role": "picture"}, *children], "takes": []}
        ]
        job.assembly_plan = plan
        db.commit()
    reply = await project.remake()
    assert project.planned_title == (WAS if title_stays else None), reply.content
    assert "Lizbon" not in str(reply.payload.get("hand_title"))


@pytest.mark.asyncio
async def test_an_undo_in_chat_is_not_a_change_by_hand(project: Project) -> None:
    """H10: over Kria's words nothing is hers; over hers, they are hers again."""
    say_selam = {"op": "rewrite_text", "selector": TITLE, "text": "Selam"}
    await project.say('Başlığı "Selam" yap', ops=[say_selam], read=_reading("Selam"))
    await project.say("geri al", ops=[{"op": UNDO_OP}])
    assert project.title()["text"] == WAS
    await project.remake(title="Selam")
    assert project.planned_title == "Selam"  # as before this fix: the chat's newest words
    await _dismiss_card(project.chat)

    project.save(_retitled(project.rows(), NOW))
    await project.say('Başlığı "Merhaba" yap', ops=[{**say_selam, "text": "Merhaba"}])
    await project.say("geri al", ops=[{"op": UNDO_OP}])
    assert project.title()["text"] == NOW
    await project.remake()
    assert project.planned_title == NOW


@pytest.mark.asyncio
async def test_a_request_about_something_else_says_nothing_about_the_title(
    project: Project,
) -> None:
    """H12."""
    project.save(_retitled(project.rows(), NOW))
    label = next(row for row in project.rows() if row["id"].startswith("clip-label"))
    op = {"op": "patch_text", "selector": {"ids": [label["id"]]}, "patch": {"color": "#00FF00"}}
    reply = await project.say("Make the first label green", ops=[op])
    assert reply.event_type == "draft_applied", reply.content
    assert WAS not in reply.content and NOW not in reply.content, reply.content
    assert not reply.payload.get("requirement_receipts")


@pytest.mark.asyncio
async def test_another_text_changed_by_hand_is_not_the_title(project: Project) -> None:
    """H13: a label reworded and a note added in the editor leave the title as it was asked."""
    rows = project.rows()
    label = next(row for row in rows if row["id"].startswith("clip-label"))
    note = {**label, "id": str(uuid.uuid4()).upper(), "text": "My note", "role": None}
    rows = [{**row, "text": "Mine"} if row is label else row for row in rows]
    project.save([*rows, note])
    await project.remake()
    assert project.planned_title == WAS


@pytest.mark.asyncio
async def test_words_approved_on_a_card_and_then_changed_by_hand(project: Project) -> None:
    """H14: the approval was of the old words: the remake is not refused, nor titled with them."""
    with sync_session() as db:
        digest = media_digest(snapshot_media(db.get(PlanItem, project.item_id)))
        resolution = {
            "target": "opening_title",
            "status": "creator_supplied",
            "text": WAS,
            "dependency_digest": digest,
        }
        thread = db.get(CreationThread, project.thread_id)
        _event(db, thread, "assistant", "Tamam.", creative_copy_resolution=resolution)
        db.commit()
    project.save(_retitled(project.rows(), NOW))
    for number in (1, 2):
        await project.remake()
        assert project.planned_title == NOW, number
        job = await project.render()
        assert job.all_candidates["creator_strategy"]["opening_title"] == NOW, number


@pytest.mark.asyncio
async def test_the_planner_writing_her_words_itself_asks_nothing(project: Project) -> None:
    """Her words are in no message, so the wording check must know them as hers."""
    project.save(_retitled(project.rows(), NOW))
    reply = await project.remake(title=NOW)
    assert project.planned_title == NOW, reply.content
    [prompt] = project.chat.models.main_prompts
    assert f'It now reads "{NOW}"' in prompt


@pytest.mark.asyncio
async def test_with_nothing_changed_by_hand_a_remake_is_what_it_was(project: Project) -> None:
    """H16."""
    reply = await project.remake()
    assert project.planned_title == WAS
    assert "hand_title" not in reply.payload
    [prompt] = project.chat.models.main_prompts
    assert "in the editor. It now reads" not in prompt


def _two_lines(row: dict[str, Any]) -> list[dict[str, Any]]:
    """A picked look: the title on two rows, as `phone_title_look` draws one."""
    lines = []
    for number, text in enumerate(("Weekend in", "Lisbon"), start=1):
        look = {"line": number, "lines": 2, "style": "intro_accent"}
        params = {**(row.get("source_params") or {}), "title_look": look}
        row_id = row["id"] if number == 1 else f"{row['id']}-line-{number}"
        lines.append({**row, "id": row_id, "text": text, "source_params": params})
    return lines


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("line_1", "line_2", "title"),
    [
        ("Weekend in", "Porto", "Weekend in Porto"),
        (NOW, None, NOW),
        ("Weekend in", "Lisbon", WAS),
    ],
    ids=["one_line_reworded", "one_line_left", "not_reworded"],
)
async def test_a_title_on_two_rows_is_read_as_one(
    monkeypatch: pytest.MonkeyPatch, line_1: str, line_2: str | None, title: str
) -> None:
    """H11."""
    project = Project(monkeypatch, titled=_two_lines)
    words = {"guided-title": line_1, "guided-title-line-2": line_2}
    rows = [{**row, "text": words.get(row["id"], row["text"])} for row in project.rows()]
    project.save([row for row in rows if row["text"]])
    reply = await project.remake()
    assert project.planned_title == title
    assert ("hand_title" in reply.payload) is (title != WAS)


@pytest.mark.asyncio
async def test_a_title_chat_added_and_she_then_changed_by_hand(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """KRI-1928's title: chat put it on a video that had none, so only the chat's draft says what
    Kria wrote there."""
    project = Project(monkeypatch, titled=lambda _row: [])
    add = {"op": "add_text", "text": WAS, "start_s": 0.0, "end_s": 3.0, "as_title": True}
    ask = {"operation": "add", "kind": "text", "scope": "title", "literal": WAS}
    read = {"updates": [{**ask, "description": f"Title: {WAS}"}]}
    await project.say(f'Add the title "{WAS}"', ops=[add], read=read)
    [added] = [row for row in project.rows() if row["text"] == WAS]
    rows = [{**row, "text": NOW} if row["id"] == added["id"] else row for row in project.rows()]
    project.save(rows)

    reply = await project.say(BLUE, ops=[TO_BLUE], read=_reading())
    assert WAS not in reply.content, reply.content
    assert [r["status"] for r in reply.payload["requirement_receipts"]] == ["met"]
    await project.remake()
    assert project.planned_title == NOW


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("words", "how", "hers"),
    [
        (NOW, "saved", True),
        (NOW, "not_saved", True),
        (None, "saved", False),
        (NOW, "drawn_by_kria", False),
    ],
    ids=["reworded", "reworded_not_saved", "saved_something_else", "kria_drew_other_words"],
)
async def test_a_talking_title_changed_by_hand(
    monkeypatch: pytest.MonkeyPatch, words: str | None, how: str, hers: bool
) -> None:
    """The Talking renderer keeps no copy of the title it drew: the asked words stand in for it.
    Its first render already says "edited by the user", so only a Save counts: words Kria drew
    differently are Kria's fault (H3), never her title."""
    from tests.kria.test_kri1660_intro_look_e2e_postgres import _saved_talking_edit
    from tests.kria.test_kri1843_remake_after_chat_edits_postgres import REDO

    saved = _saved_talking_edit(monkeypatch, needs_title=False, native=False)
    for key in (
        "kria_creative_brief_enabled",
        "kria_brief_binding_enabled",
        "phone_rendering_enabled",
        "phone_subtitled_rendering_enabled",
        "subtitled_archetype_enabled",
        "kria_editor_state_turns_enabled",
    ):
        monkeypatch.setattr(settings, key, True)
    monkeypatch.setattr(settings, "intro_scene_enabled", False)
    for key in ("kria_clip_understanding_enabled", "clip_intents_enabled"):
        monkeypatch.setattr(settings, key, False)

    async def extract(*_args: Any, **_kwargs: Any) -> Any:  # noqa: ANN401
        return SimpleNamespace(
            brief_updates=[], request_scope="rebuild", starts_fresh=True, clarification=None
        )

    monkeypatch.setattr(planner, "_call_brief_extractor", extract)
    with sync_session() as db:
        job = db.get(Job, saved.ready.id)
        plan = copy.deepcopy(job.assembly_plan)
        rows = plan["variants"][0]["text_elements"]
        lines = [row for row in rows if row["id"].startswith("opening-title")]
        asked = " ".join(row["text"] for row in lines)
        stored = copy.deepcopy(rows)
        lines[0]["text"] = words or lines[0]["text"]
        variant = plan["variants"][0]
        editor_state = None
        if how == "not_saved":
            editor_state = {
                "base_generation": variant["render_generation_id"],
                "client_state_id": "typed",
                "lanes": {"text_elements": rows},
            }
            variant["text_elements"] = stored
        variant["text_elements_user_edited"] = True
        if how == "saved":
            variant["editor_render_attempt"] = {"generation_id": "saved"}
        job.assembly_plan = plan
        job.all_candidates = {"creator_strategy": {"opening_title": asked}}
        _event(db, db.get(CreationThread, saved.thread_id), "user", f'Title it "{asked}"')
        db.commit()
    script = copy.deepcopy(REDO)
    script["main_creator"]["action"]["strategy"]["opening_title"] = asked
    with _build(PHONE):
        reply = await saved.chat.send(REMAKE, script, editor_state=editor_state)
    assert reply.event_type == "draft_applied", reply.content
    shown = " ".join(row["text"] for row in lines)
    assert (shown != asked) is (words is not None)
    assert saved.chat.strategy["opening_title"] == (shown if hers else asked)
    record = reply.payload.get("hand_title")
    wanted = {"text": shown, "was": [asked], "job_id": str(saved.ready.id)}
    assert record == (wanted if hers else None)


def _draw_wrong(project: Project, drawn: str, asked: str) -> None:
    """Kria's remake asked for ``asked`` and drew ``drawn``: both copies of the video say so."""
    with sync_session() as db:
        job = db.get(Job, project.job_id)
        plan = copy.deepcopy(job.assembly_plan)
        blob = json.dumps(plan).replace(asked, drawn)
        job.assembly_plan = json.loads(blob)
        db.commit()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "message",
    ["put the original title back", "eski başlığa dön"],
    ids=["en_restore", "tr_restore"],
)
async def test_a_later_restore_request_wins_without_quoting_the_old_words(
    project: Project, message: str
) -> None:
    """H22: the newer chat request wins even when it does not quote the old words."""
    project.save(_retitled(project.rows(), NOW))
    reply = await project.remake(
        message,
        title=WAS,
        updates=[
            {
                "operation": "add",
                "kind": "text",
                "scope": "title",
                "description": message,
                "facts": {"restore_earlier_title": True},
            }
        ],
    )
    assert project.planned_title == WAS, reply.content
    assert NOW not in (project.planned_title or "")


@pytest.mark.asyncio
async def test_after_a_hand_deletion_asking_for_the_title_again_brings_one_back(
    project: Project,
) -> None:
    """H22: once she deleted the title, a later request for one is newer and wins."""
    project.save([row for row in project.rows() if row["id"] != "guided-title"])
    reply = await project.remake(
        "add the title again",
        title=WAS,
        updates=[
            {
                "operation": "add",
                "kind": "text",
                "scope": "title",
                "description": "add the title again",
                "facts": {"restore_earlier_title": True},
            }
        ],
    )
    assert project.planned_title == WAS, reply.content
    assert "opening_title" not in (project.chat.strategy.get("omitted_copy_targets") or [])


@pytest.mark.asyncio
async def test_a_title_kria_drew_wrong_after_a_remake_is_still_partly(
    project: Project,
) -> None:
    """H23: the remake recorded her words; Kria then drew a typo. The typo is not hers."""
    project.save(_retitled(project.rows(), NOW))
    await project.remake()
    assert project.planned_title == NOW
    await project.render()
    _draw_wrong(project, "Harik", NOW)
    assert project.title()["text"] == "Harik"
    reply = await project.say(BLUE, ops=[TO_BLUE], read=_reading_new(NOW))
    assert "Partly" in reply.content and NOW in reply.content, reply.content
    await project.remake()
    assert project.planned_title == NOW


@pytest.mark.asyncio
async def test_deleting_one_line_of_a_two_line_title_is_her_edit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """H24: only "Lisbon" is gone; "Weekend in" is unchanged, and that is still her edit."""
    project = Project(monkeypatch, titled=_two_lines)
    rows = [row for row in project.rows() if row["id"] != "guided-title-line-2"]
    project.save(rows)
    reply = await project.remake()
    assert project.planned_title == "Weekend in", reply.content
    assert "hand_title" in reply.payload
    assert WAS not in reply.content, reply.content


_KEEP_HER_TITLE = (
    "Make it again but keep my title",
    "Videoyu tekrar yap, başlık aynı kalsın",
    "Make the title blue again",
    "Başlığı tekrar mavi yap",
    "Put the music back and make the title bigger",
    "Baştan başla, tekrar yap",
)


@pytest.mark.asyncio
@pytest.mark.parametrize("message", _KEEP_HER_TITLE)
async def test_an_unrelated_request_keeps_the_title_she_changed_by_hand(
    project: Project, message: str
) -> None:
    """H25: naming the title, or asking to remake, is not a request for the old words."""
    project.save(_retitled(project.rows(), NOW))
    reply = await project.remake(message, title=WAS)
    assert project.planned_title == NOW, reply.content
    assert WAS not in reply.content, reply.content


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "updates",
    [
        [
            {
                "operation": "change",
                "target_requirement_id": "r1",
                "literal": WAS,
                "description": "Make the title blue again",
            }
        ],
        [
            {
                "operation": "add",
                "kind": "text",
                "scope": "title",
                "literal": WAS,
                "description": "Make the title blue again",
            }
        ],
    ],
    ids=["rebuild_change_repeats_old_literal", "add_repeats_old_literal"],
)
async def test_a_repeated_old_literal_on_an_unrelated_request_keeps_her_title(
    project: Project, updates: list[dict[str, Any]]
) -> None:
    """H27: a leftover old literal is the earlier requirement, not a request to restore it."""
    project.save(_retitled(project.rows(), NOW))
    reply = await project.remake(
        "Make the title blue again", title=WAS, fresh=False, updates=updates
    )
    assert project.planned_title == NOW, reply.content
    assert WAS not in reply.content, reply.content


@pytest.mark.asyncio
async def test_a_fresh_restyle_add_without_a_literal_keeps_her_title(project: Project) -> None:
    """H28: a title add that only restyles the title is not a request to restore earlier words."""
    project.save(_retitled(project.rows(), NOW))
    reply = await project.remake(
        "Start over and make the title blue",
        title=WAS,
        updates=[
            {
                "operation": "add",
                "kind": "text",
                "scope": "title",
                "description": "make the title blue",
            }
        ],
    )
    assert project.planned_title == NOW, reply.content
    assert WAS not in reply.content, reply.content


@pytest.mark.asyncio
async def test_restoring_while_the_title_requirement_is_live_wins(project: Project) -> None:
    """H29: with the title requirement still live, a restore is a change of that requirement."""
    project.save(_retitled(project.rows(), NOW))
    reply = await project.remake(
        "put the original title back",
        title=WAS,
        fresh=False,
        updates=[
            {
                "operation": "change",
                "target_requirement_id": "r1",
                "description": "put the original title back",
                "facts": {"restore_earlier_title": True},
            }
        ],
    )
    assert project.planned_title == WAS, reply.content
    assert NOW not in (project.planned_title or "")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "message",
    ["Add music, but no title", "Müzik ekle, başlık olmasın"],
    ids=["en_no_title", "tr_no_title"],
)
async def test_after_a_hand_deletion_asking_for_no_title_keeps_it_out(
    project: Project, message: str
) -> None:
    """H25: after she deleted the title, a request for none must not bring it back."""
    project.save([row for row in project.rows() if row["id"] != "guided-title"])
    reply = await project.remake(message, title=WAS)
    assert project.planned_title is None, reply.content
    assert project.chat.strategy.get("omitted_copy_targets") == ["opening_title"]
    assert WAS not in reply.content, reply.content


def _talking_two_lines(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The Talking title as two look lines, so the last line can be deleted on its own."""
    first = next(row for row in rows if str(row["id"]).startswith("opening-title"))
    return [
        {
            **first,
            "id": "opening-title",
            "text": "Weekend in",
            "source_params": {
                **(first.get("source_params") or {}),
                "title_look": {"line": 1, "lines": 2, "style": "intro_accent"},
            },
        },
        {
            **first,
            "id": "opening-title-line-2",
            "text": "Lisbon",
            "source_params": {
                **(first.get("source_params") or {}),
                "title_look": {"line": 2, "lines": 2, "style": "intro_accent"},
            },
        },
        *[row for row in rows if not str(row["id"]).startswith("opening-title")],
    ]


@pytest.mark.asyncio
async def test_deleting_the_last_line_of_a_talking_title_is_her_edit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """H26: Talking keeps no drawn copy; a removed last line is still her edit."""
    from tests.kria.test_kri1660_intro_look_e2e_postgres import _saved_talking_edit
    from tests.kria.test_kri1843_remake_after_chat_edits_postgres import REDO

    saved = _saved_talking_edit(monkeypatch, needs_title=False, native=False)
    for key in (
        "kria_creative_brief_enabled",
        "kria_brief_binding_enabled",
        "phone_rendering_enabled",
        "phone_subtitled_rendering_enabled",
        "subtitled_archetype_enabled",
        "kria_editor_state_turns_enabled",
    ):
        monkeypatch.setattr(settings, key, True)
    monkeypatch.setattr(settings, "intro_scene_enabled", False)
    for key in ("kria_clip_understanding_enabled", "clip_intents_enabled"):
        monkeypatch.setattr(settings, key, False)

    async def extract(*_args: Any, **_kwargs: Any) -> Any:  # noqa: ANN401
        return SimpleNamespace(
            brief_updates=[], request_scope="rebuild", starts_fresh=True, clarification=None
        )

    monkeypatch.setattr(planner, "_call_brief_extractor", extract)
    with sync_session() as db:
        job = db.get(Job, saved.ready.id)
        plan = copy.deepcopy(job.assembly_plan)
        variant = plan["variants"][0]
        rows = _talking_two_lines(variant["text_elements"])
        asked = "Weekend in Lisbon"
        variant["text_elements"] = [
            {**row, "removed": True} if row["id"] == "opening-title-line-2" else row for row in rows
        ]
        variant["text_elements_user_edited"] = True
        variant["editor_render_attempt"] = {"generation_id": "saved"}
        job.assembly_plan = plan
        job.all_candidates = {"creator_strategy": {"opening_title": asked}}
        _event(db, db.get(CreationThread, saved.thread_id), "user", f'Title it "{asked}"')
        db.commit()
    script = copy.deepcopy(REDO)
    script["main_creator"]["action"]["strategy"]["opening_title"] = asked
    with _build(PHONE):
        reply = await saved.chat.send(REMAKE, script)
    assert reply.event_type == "draft_applied", reply.content
    assert saved.chat.strategy["opening_title"] == "Weekend in", reply.content
    assert asked not in reply.content, reply.content
    assert reply.payload.get("hand_title", {}).get("text") == "Weekend in"


@pytest.mark.asyncio
async def test_a_restore_naming_the_old_words_while_the_title_ask_is_live_sticks(
    project: Project,
) -> None:
    """H29 + H30: with the title requirement still live, the extractor files the restore as a
    `change` that also writes the old words out. They win, and a remake after the card is
    closed keeps them instead of going back to her hand-changed title."""
    project.save(_retitled(project.rows(), NOW))
    reply = await project.remake(
        "put the original title back",
        title=WAS,
        fresh=False,
        updates=[
            {
                "operation": "change",
                "target_requirement_id": "r1",
                "literal": WAS,
                "description": "put the original title back",
                "facts": {"restore_earlier_title": True},
            }
        ],
    )
    assert project.planned_title == WAS, reply.content
    await _dismiss_card(project.chat)
    await project.remake()
    assert project.planned_title == WAS


@pytest.mark.asyncio
async def test_a_fresh_size_ask_on_the_title_keeps_her_title(project: Project) -> None:
    """H25 + H28: "bigger" is a look change like "blue"; a literal-less add without the restore
    fact never brings the old words back."""
    project.save(_retitled(project.rows(), NOW))
    reply = await project.remake(
        "Make the title bigger",
        title=WAS,
        updates=[
            {
                "operation": "add",
                "kind": "text",
                "scope": "title",
                "description": "Make the title bigger",
            }
        ],
    )
    assert project.planned_title == NOW, reply.content
    assert WAS not in reply.content, reply.content
