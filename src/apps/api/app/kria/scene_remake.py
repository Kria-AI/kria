"""What the chat knows and says about Kria's scenes in a new version of the video (KRI-1864).

``services.carried_scenes`` keeps the scenes over their words. This is the chat's side:

* The Main Creator reads which scenes Kria made and which live asks may be asks for one. Told
  nothing, it read "add a short scene when I say 12 goals" as missing footage and asked for an
  upload (prod thread 275f9d57). It answers with a typed link per ask: this scene, or none.
* The server takes a link only for an ask it offered and a scene it made (``Remake.asks``), for
  an ask at words the creator named only when the scenes are for those words, and for an ask that
  names a file only when that is the scene, or the take it lies in (``Remake.needs``). A linked ask
  stays in the request: it is only no longer held as "not done yet", and the plan says what
  happens to it. An ask left unlinked is treated as before.
* A link is the model's word, so it answers only where no checker does: what a checker found
  missing (the title, the captions, a photo) stays missing whatever the ask is linked to, and
  the link goes no further than the plan (`answered`). The checker of what is shown at a spoken
  word reads the link itself (``PlanFacts.scene_asks``).
* The plan and the finished video say what became of every scene, in the creator's language.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.kria.brief import BriefRequirement, CreativeBrief
from app.kria.brief_checks import (
    is_scene_reason,
    named_media,
    said_at_its_words,
    scene_ask_receipt,
)
from app.kria.contracts import RequirementReceipt
from app.kria.reply_language import say
from app.services.carried_scenes import (
    MAX_SCENES,
    AskState,
    Carried,
    CarriedScene,
    InEdit,
    Reason,
    Settled,
    in_edit,
)

MAX_ASKS = 24
_NARRATED_FORMATS = frozenset({"narrated", "narrated_planned", "narrated_ready"})


@dataclass(frozen=True)
class Remake:
    """A chat with scenes, when its video is planned again."""

    # Kria's scenes as the Main Creator reads them, and the asks it may link to one.
    made: tuple[dict[str, Any], ...]
    asks: tuple[dict[str, str], ...]
    # The model's short id of each scene -> its Visuals id.
    asset_ids: Mapping[str, str] = field(default_factory=dict)
    # An ask for something at words the creator says, or for a file it names -> for each phrase
    # the Visuals ids of the scenes that are for those words, and for the file those that are it.
    needs: Mapping[str, tuple[frozenset[str], ...]] = field(default_factory=dict)

    def for_model(self) -> dict[str, Any]:
        return {"made": list(self.made), "asks": list(self.asks)}

    def linked(self, answers: Iterable[Any]) -> dict[str, tuple[str, ...]]:
        """Requirement id -> the Visuals ids of the scenes made for it (none: not made yet), of
        the answers that name an ask and scenes of this chat. One that names a scene the chat
        does not have, or an ask answered twice, is no answer; nor is one without a scene for
        each of the words and the file its ask names (`needs`)."""
        offered = {ask["id"] for ask in self.asks}
        links: dict[str, tuple[str, ...] | None] = {}
        for answer in answers:
            ask, scenes = answer.requirement_id, dict.fromkeys(answer.scene_ids)
            if ask not in offered or not self.asset_ids.keys() >= scenes.keys():
                continue
            links[ask] = None if ask in links else tuple(self.asset_ids[key] for key in scenes)
        return {
            ask: assets
            for ask, assets in links.items()
            if assets is not None and all(one & {*assets} for one in self.needs.get(ask, ()))
        }


async def for_new_version(
    db: AsyncSession,
    *,
    thread_id: uuid.UUID,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    brief: CreativeBrief | None,
    prior: CreativeBrief | None,
    editor_state: Any = None,
) -> Remake | None:
    """None for a chat with no scene and no ask for one, or with scenes switched off."""
    from app.services.generated_scenes import generated_scenes_available  # noqa: PLC0415

    if not generated_scenes_available(owner_id):
        return None
    found: InEdit | None = await db.run_sync(
        lambda session: in_edit(session, owner_id, item_id, editor_state)
    )
    asked = await _asked_in_scene_turns(db, thread_id, brief)
    if found is None and not asked:
        return None
    known = {req.id for req in prior.requirements} if prior is not None else set()
    offered = [
        req
        for req in (brief.live() if brief is not None else ())
        if req.id in asked or req.id not in known
    ][:MAX_ASKS]
    asks = [{"id": req.id, "text": req.text()[:400]} for req in offered]
    scenes = found.made if found else ()
    said = {scene.asset_id: scene.said for scene in scenes}
    takes = {scene.asset_id: scene.takes for scene in scenes}
    needs = {}
    for req in offered:
        file = named_media(req, takes)
        needs[req.id] = (*(said_at_its_words(req, said) or ()), *(() if file is None else (file,)))
    made, asset_ids = [], {}
    for index, scene in enumerate(scenes[:MAX_SCENES], start=1):
        asset_ids[f"s{index}"] = scene.asset_id
        made.append(
            {
                "id": f"s{index}",
                "title": scene.title[:120],
                "shows": scene.prompt[:300],
                "in_the_video": scene.in_edit,
            }
        )
    return Remake(tuple(made), tuple(asks), asset_ids, needs)


async def _asked_in_scene_turns(
    db: AsyncSession, thread_id: uuid.UUID, brief: CreativeBrief | None
) -> set[str]:
    """The live asks that may be asks for a scene: recorded by a turn that started one, or by the
    request the first video's named scenes were read from."""
    from app.kria import scene_set  # noqa: PLC0415
    from app.models import CreationThread, CreatorAgentTurn  # noqa: PLC0415

    if brief is None or not brief.live():
        return set()
    sets = await db.scalar(
        select(CreationThread.state[scene_set.STATE_KEY]).where(CreationThread.id == thread_id)
    )
    named_at = [
        datetime.fromisoformat(rec["opened_at"])
        for rec in (sets or {}).values()
        if rec.get("planned") == "named"
    ]
    started = func.jsonb_typeof(CreatorAgentTurn.plan_json["scene_actions"]) == "array"
    rows = await db.execute(
        select(CreatorAgentTurn.id, CreatorAgentTurn.created_at, started).where(
            CreatorAgentTurn.thread_id == thread_id
        )
    )
    turns = {
        str(turn_id)
        for turn_id, created_at, starts in rows
        if starts or any(created_at <= at for at in named_at)
    }
    return {req.id for req in brief.live() if req.source_turn_id in turns}


# -- the plan --------------------------------------------------------------------------------------


def _host(strategy: Mapping[str, Any]) -> str | None:
    """Whose words the planned video plays, as the phone's dispatch routes it: the take's, the
    recording's, or none a scene can lie over."""
    edit_format = strategy.get("edit_format")
    if edit_format in _NARRATED_FORMATS and strategy.get("audio_strategy") == "voiceover":
        return "voiceover"
    return "talking" if edit_format in {"subtitled", *_NARRATED_FORMATS} else None


def _judged(
    scenes: Iterable[CarriedScene], strategy: Mapping[str, Any]
) -> tuple[CarriedScene, ...]:
    """``scenes``, and the ones tied to words this video does not play stay behind."""
    host = _host(strategy)
    return tuple(
        scene
        if scene.stays is not None or scene.host == host
        else scene.model_copy(update={"stays": "format"})
        for scene in scenes
    )


def planned(
    found: InEdit | None, links: Mapping[str, tuple[str, ...]], strategy: Mapping[str, Any]
) -> Carried | None:
    """What the draft of the new version pins. None when Kria made no scene for this video and
    the request asks for none."""
    if found is None:
        return Carried(asks=dict.fromkeys(links, ())) if links else None
    made = {scene.asset_id for scene in found.made}
    return Carried(
        scenes=_judged(found.scenes, strategy),
        asks={
            ask: tuple(asset for asset in assets if asset in made) for ask, assets in links.items()
        },
        generation=found.generation,
        first=found.first,
    )


def approved(
    pinned: Carried, scenes: Iterable[CarriedScene], strategy: Mapping[str, Any]
) -> Carried:
    """What the job gets: ``pinned`` with the scenes of the edit as it is at the approval
    (`carried_scenes.at_approval`)."""
    return pinned.model_copy(update={"scenes": _judged(scenes, strategy)})


def with_scene_asks(
    receipts: Iterable[RequirementReceipt],
    requirements: Iterable[BriefRequirement],
    states: Mapping[str, AskState],
    *,
    finished: bool = False,
) -> list[RequirementReceipt]:
    """``receipts`` with the scenes' answer for each linked ask that no checker decided, in the
    plan or in the ``finished`` video; a checker's own verdict stands. An ask whose scene the
    creator took out themselves has none: it was done, and "Couldn't" or "Done" would both be
    false. The plan says it once (`plan_reply`)."""
    live = {req.id: req for req in requirements if req.live and req.id in states}

    def answer(receipt: RequirementReceipt) -> RequirementReceipt | None:
        req = live.get(receipt.requirement_id)
        if req is None or (
            receipt.verification == "checked" and not is_scene_reason(receipt.reason)
        ):
            return receipt
        if states[req.id] == "out":
            return None
        return scene_ask_receipt(req, states[req.id], finished=finished)

    return [said for receipt in receipts if (said := answer(receipt)) is not None]


def _names(scenes: Iterable[CarriedScene]) -> str:
    return ", ".join(f"“{scene.title}”" for scene in scenes)


def answered(carried: Carried, receipts: Iterable[RequirementReceipt]) -> Carried:
    """``carried`` without the links of the asks that ``receipts`` (`with_scene_asks`) answers
    some other way: a checker found them done or missing, or this kind of video cannot do them.
    What the plan did not take a scene for, the finished video is not judged by it either."""
    other = {r.requirement_id for r in receipts if not is_scene_reason(r.reason)}
    asks = {ask: assets for ask, assets in carried.asks.items() if ask not in other}
    return carried.model_copy(update={"asks": asks})


def plan_reply(carried: Carried | None) -> str | None:
    """What the plan says about the scenes: which come along, and which stay behind. A kept scene
    whose ask has its own row in the plan (`with_scene_asks`) is said there."""
    if carried is None:
        return None
    states = carried.states()
    in_a_row = {
        asset for ask, assets in carried.asks.items() if states[ask] == "kept" for asset in assets
    }
    keeps = [
        scene for scene in carried.scenes if scene.stays is None and scene.asset_id not in in_a_row
    ]
    stays = [scene for scene in carried.scenes if scene.stays is not None]
    said = []
    if keeps:
        said.append(
            say(
                en="I'll keep the scene I made ({names}) over the same words.",
                tr="Yaptığım sahneyi ({names}) aynı sözlerin üzerinde tutacağım.",
                names=_names(keeps),
            )
            if len(keeps) == 1
            else say(
                en="I'll keep the scenes I made ({names}), each over the same words.",
                tr="Yaptığım sahneleri ({names}) kendi sözlerinin üzerinde tutacağım.",
                names=_names(keeps),
            )
        )
    if stays:
        said.append(
            say(
                en="{names} won't be in the new version, but it stays in your Visuals. You can "
                "add it again once the video is ready.",
                tr="{names} yeni sürümde olmayacak ama Görseller'inde kalıyor. Video hazır "
                "olunca yeniden ekleyebilirsin.",
                names=_names(stays),
            )
            if len(stays) == 1
            else say(
                en="{names} won't be in the new version, but they stay in your Visuals. You can "
                "add them again once the video is ready.",
                tr="{names} yeni sürümde olmayacak ama Görseller'inde kalıyorlar. Video hazır "
                "olunca yeniden ekleyebilirsin.",
                names=_names(stays),
            )
        )
    if "out" in states.values():
        said.append(
            say(
                en="A scene I made isn't in your video now, so the new version starts without it. "
                "It's still in your Visuals.",
                tr="Yaptığım bir sahne şu anki videonda yok, o yüzden yeni sürüm de onsuz "
                "başlıyor. Hâlâ Görseller'inde duruyor.",
            )
        )
    return " ".join(said) or None


# -- the finished video ----------------------------------------------------------------------------


def _why(reason: Reason) -> str:
    if reason in ("words_gone", "clip_gone"):
        return say(
            en="the words it was over aren't in this video",
            tr="üzerinde durduğu sözler bu videoda yok",
        )
    if reason == "words_unclear":
        return say(
            en="you say its words a different number of times now, so I couldn't tell where it "
            "goes",
            tr="sözlerini artık farklı sayıda söylüyorsun, nereye gideceğini anlayamadım",
        )
    if reason == "overlaps_card":
        return say(
            en="another picture is there now",
            tr="şimdi orada başka bir görsel var",
        )
    if reason == "past_end":
        return say(
            en="the video ends before the scene does",
            tr="video sahneden önce bitiyor",
        )
    if reason == "format":
        return say(
            en="I can't keep a scene in this kind of video",
            tr="bu tür bir videoda sahneyi koruyamıyorum",
        )
    return say(en="I couldn't put it in", tr="onu yerleştiremedim")


def review_note(settled: Settled | None) -> str | None:
    """Every scene the plan promised and the finished video does not show, with the two ways
    on. None when all of them are there."""
    if settled is None or not settled.left_out:
        return None
    said = []
    waiting = 0
    for scene, reason in settled.left_out:
        if reason == "asset_gone":
            said.append(
                say(
                    en="“{title}” isn't in the video: you deleted it from your Visuals.",
                    tr="“{title}” videoda yok: onu Görseller'inden sildin.",
                    title=scene.title,
                )
            )
            continue
        waiting += 1
        said.append(
            say(
                en="“{title}” isn't in the video: {why}.",
                tr="“{title}” videoda yok: {why}.",
                title=scene.title,
                why=_why(reason),
            )
        )
    if waiting:
        said.append(
            say(
                en="It's still in your Visuals. Choose a time for it there, or leave it out.",
                tr="Hâlâ Görseller'inde duruyor. Orada ona bir zaman seç ya da dışarıda bırak.",
            )
            if waiting == 1
            else say(
                en="They're still in your Visuals. Choose a time for them there, or leave them "
                "out.",
                tr="Hâlâ Görseller'inde duruyorlar. Orada onlara bir zaman seç ya da dışarıda "
                "bırak.",
            )
        )
    return " ".join(said)
