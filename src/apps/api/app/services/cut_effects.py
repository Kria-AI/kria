"""The effect on a cut of a Montage (KRI-1827, docs/pipelines/video-groups.md).

The group's ``cut`` placement is the only record: which two clips, how long, its balance. Every
compile of the phone recipe looks the cut up again and plays the accepted take over it
(`compiled`). When it cannot play, the video keeps its plain cut and the group keeps its record, so
the effect comes back by itself once the reason is gone. It never moves to another cut.

The moves are each one draft revision, which Undo takes back. Nothing here reaches the provider: a
take is ordered with `boundary_frames` and accepted in `effect_group_takes.py`.
"""

from __future__ import annotations

import contextlib
import copy
import json
import math
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any, Literal

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.config import settings
from app.kria.recipes_v2 import EditRecipeV2
from app.kria.reply_language import thread_reply_language
from app.kria.spoken_text_ask import SPOKEN_TEXT_ELEMENT_PREFIX
from app.models import PlanItemAsset
from app.pipeline.phone_cut_effects import (
    FPS,
    Anchor,
    CutBlocked,
    ResolvedCut,
    fits,
    with_takes,
    without_takes,
)
from app.pipeline.phone_loops import resolve, with_music_faded
from app.pipeline.scene_doc import CANVAS_H, CANVAS_W
from app.schemas.effect_group import MAX_GROUPS, VERSION, EffectGroup
from app.services import clip_grades, effect_groups, footage_changes, scene_placement
from app.services.effect_groups import Group
from app.services.phone_sources import PhoneVisualBinding
from app.services.scene_host import scene_host

# Private to the server: it holds storage paths (`public_assembly_plan`).
STATE_FIELD = "_cut_effects_v1"

_WORDS: dict[str, tuple[str, str, str]] = {
    # Why it is off.
    "effect_groups_disabled": (
        "Cut effects aren't available for this account.",
        "Kesme efektleri bu hesapta kullanılamıyor.",
        "Schnitteffekte sind für dieses Konto nicht verfügbar.",
    ),
    "unsupported_client": (
        "Update the app to use cut effects. Your video keeps its normal cut.",
        "Kesme efektleri için uygulamayı güncelle. Videon normal kesmesini koruyor.",
        "Aktualisiere die App für Schnitteffekte. Dein Video behält den normalen Schnitt.",
    ),
    "not_a_montage": (
        "Cut effects only work in a Montage.",
        "Kesme efektleri yalnızca Montaj videolarında çalışır.",
        "Schnitteffekte funktionieren nur in einer Montage.",
    ),
    "clip_missing": (
        "One of the two clips is gone, so the effect is off.",
        "İki klipten biri artık yok, bu yüzden efekt kapalı.",
        "Einer der beiden Clips fehlt, deshalb ist der Effekt aus.",
    ),
    "not_neighbours": (
        "The two clips are no longer next to each other, so the effect is off.",
        "İki klip artık yan yana değil, bu yüzden efekt kapalı.",
        "Die beiden Clips liegen nicht mehr nebeneinander, deshalb ist der Effekt aus.",
    ),
    "transition": (
        "There's a transition here already. Remove it to use a cut effect.",
        "Burada zaten bir geçiş var. Kesme efekti için önce onu kaldır.",
        "Hier ist schon ein Übergang. Entferne ihn, um einen Schnitteffekt zu nutzen.",
    ),
    "scene_clip": (
        "A generated clip can't have a cut effect beside it.",
        "Üretilmiş bir klibin yanında kesme efekti olamaz.",
        "Neben einem generierten Clip ist kein Schnitteffekt möglich.",
    ),
    "clip_too_short": (
        "One of the clips is too short for this effect. Make the effect shorter.",
        "Kliplerden biri bu efekt için çok kısa. Efekti kısalt.",
        "Einer der Clips ist zu kurz für diesen Effekt. Mach den Effekt kürzer.",
    ),
    "full_screen_visual": (
        "A full-screen visual already covers this cut.",
        "Bu kesmenin üzerinde zaten tam ekran bir görsel var.",
        "Ein bildschirmfüllendes Bild oder Video liegt schon auf diesem Schnitt.",
    ),
    "timed_card": (
        "A card is shown over this cut. Move it first.",
        "Bu kesmenin üzerinde bir kart gösteriliyor. Önce onu taşı.",
        "Über diesem Schnitt wird eine Karte gezeigt. Verschiebe sie zuerst.",
    ),
    "protected_dialogue": (
        "Someone is speaking a captioned line here, so the picture stays.",
        "Burada altyazılı bir cümle söyleniyor, bu yüzden görüntü kalıyor.",
        "Hier wird ein untertitelter Satz gesprochen, deshalb bleibt das Bild.",
    ),
    "other_cut_effect": (
        "Another cut effect is too close.",
        "Başka bir kesme efekti çok yakın.",
        "Ein anderer Schnitteffekt ist zu nah.",
    ),
    # Why the take does not play.
    "take_stale": (
        "The video around this cut changed. Make the effect again to use it.",
        "Bu kesmenin çevresindeki görüntü değişti. Kullanmak için efekti yeniden oluştur.",
        "Das Bild um diesen Schnitt hat sich geändert. Erstelle den Effekt neu.",
    ),
    "take_length": (
        "This clip doesn't fit the effect's length. Make the effect again to use it.",
        "Bu klip efektin süresine uymuyor. Kullanmak için efekti yeniden oluştur.",
        "Dieser Clip passt nicht zur Länge des Effekts. Erstelle den Effekt neu.",
    ),
    "take_unavailable": (
        "The effect's clip can't be found. Make the effect again to use it.",
        "Efektin klibi bulunamıyor. Kullanmak için efekti yeniden oluştur.",
        "Der Clip des Effekts wurde nicht gefunden. Erstelle den Effekt neu.",
    ),
    "not_supported": (
        "This video can't show the effect right now, so it keeps its normal cut.",
        "Bu video şu anda efekti gösteremiyor, bu yüzden normal kesmesini koruyor.",
        "Dieses Video kann den Effekt gerade nicht zeigen und behält den normalen Schnitt.",
    ),
    # Why a move was refused.
    "effect_group_missing": (
        "This effect is no longer in the video.",
        "Bu efekt artık videoda yok.",
        "Dieser Effekt ist nicht mehr im Video.",
    ),
    "effect_group_invalid": (
        "That setting doesn't work for a cut effect.",
        "Bu ayar bir kesme efekti için uygun değil.",
        "Diese Einstellung passt nicht zu einem Schnitteffekt.",
    ),
    "too_many_groups": (
        "This video already has the most effects it can hold.",
        "Bu videoda olabilecek en fazla efekt zaten var.",
        "Dieses Video hat schon die maximale Zahl an Effekten.",
    ),
    "edit_unavailable": (
        "This edit can't be changed right now. Reopen it and try again.",
        "Bu düzenleme şu anda değiştirilemiyor. Yeniden açıp tekrar dene.",
        "Diese Bearbeitung lässt sich gerade nicht ändern. Öffne sie neu und versuch es noch mal.",
    ),
    # What a draft revision is called.
    "added": ("Added a cut effect", "Kesme efekti eklendi", "Schnitteffekt hinzugefügt"),
    # KRI-1831: the loop.
    "loop_moved": (
        "The video starts or ends with another clip now, so the original end plays.",
        "Video artık başka bir kliple başlıyor ya da bitiyor, bu yüzden özgün son oynuyor.",
        "Das Video beginnt oder endet jetzt mit einem anderen Clip. Das ursprüngliche Ende läuft.",
    ),
    "end_fade": (
        "The video fades to black at the end. Remove the fade to loop it.",
        "Video sonda siyaha dönüyor. Döngü için önce bunu kaldır.",
        "Das Video wird am Ende schwarz. Entferne das Ausblenden für eine Schleife.",
    ),
    "colour_effect": (
        "A colour effect plays at the start or the end, so a loop would flash. Remove it first.",
        "Başta ya da sonda bir renk efekti var, döngüde parlama olurdu. Önce onu kaldır.",
        "Am Anfang oder Ende liegt ein Farbeffekt, die Schleife würde blitzen. "
        "Entferne ihn zuerst.",
    ),
    "opening_closes_loop": (
        "Your opening already leads from the last shot to the first. There is nothing to make.",
        "Açılışın zaten son çekimden ilk çekime geçiyor. Yapılacak bir şey yok.",
        "Deine Eröffnung führt schon von der letzten zur ersten Aufnahme. Es gibt nichts zu tun.",
    ),
    "loop_added": ("Added a loop", "Döngü eklendi", "Schleife hinzugefügt"),
    "loop_changed": ("Changed the loop", "Döngü değiştirildi", "Schleife geändert"),
    "loop_removed": ("Removed the loop", "Döngü kaldırıldı", "Schleife entfernt"),
    "changed": ("Changed a cut effect", "Kesme efekti değiştirildi", "Schnitteffekt geändert"),
    "removed": ("Removed a cut effect", "Kesme efekti kaldırıldı", "Schnitteffekt entfernt"),
}
REVIEW_CODES = frozenset({"take_stale", "take_length", "take_unavailable"})


def words(code: str, language: str | None) -> str:
    en, tr, de = _WORDS[code]
    return {"tr": tr, "de": de}.get(language or "en", en)


class CutEffectRefused(ValueError):
    """``code`` is stable (a key of `_WORDS`), ``message`` is in the chat's language."""

    def __init__(self, code: str, language: str | None = None) -> None:
        self.code, self.message = code, words(code, language)
        super().__init__(self.message)


@dataclass(frozen=True)
class CutEffectState:
    """``playing``: the take covers the cut. ``placeholder``: no take yet, the plain cut plays.
    ``bypassed``: the creator turned it off. ``off``: ``code`` says why. Only ``playing`` changes
    the video. ``needs_review``: there is a take, and the creator has to decide about it."""

    group_id: str
    state: Literal["playing", "placeholder", "bypassed", "off"]
    code: str | None = None
    cut: ResolvedCut | None = field(default=None, compare=False)

    @property
    def needs_review(self) -> bool:
        return self.code in REVIEW_CODES

    def view(self, language: str | None) -> dict[str, Any]:
        cut = self.cut
        return {
            "group_id": self.group_id,
            "state": self.state,
            "code": self.code,
            "message": words(self.code, language) if self.code else None,
            "needs_review": self.needs_review,
            "start_s": cut.start / FPS if cut else None,
            "cut_s": cut.cut / FPS if cut else None,
            "end_s": cut.end / FPS if cut else None,
        }


def cut_groups(groups: Iterable[Group]) -> list[Group]:
    return [
        group
        for group in groups
        if effect_groups.known(group) and group["placement"]["type"] in ("cut", "loop")
    ]


def _active_take(group: Group) -> dict[str, Any] | None:
    active = group.get("active_take_id")
    return next((take for take in group.get("takes") or [] if take["id"] == active), None)


def _captioned_lines(variant: Mapping[str, Any], recipe: EditRecipeV2) -> list[tuple[float, float]]:
    """When a sentence the creator chose to show is being said. A Save from the editor renumbers
    the recipe's text layers, so the edit's own rows are read as well."""
    lines = [(layer.id, layer.start, layer.end) for layer in recipe.text_layers]
    lines += [
        (str(row.get("id")), row.get("start_s"), row.get("end_s"))
        for row in variant.get("text_elements") or []
    ]
    return [
        (float(start), float(end))
        for row_id, start, end in lines
        if row_id.startswith(SPOKEN_TEXT_ELEMENT_PREFIX) and None not in (start, end)
    ]


def states(
    recipe: EditRecipeV2,
    groups: Iterable[Group],
    visuals: Mapping[str, PhoneVisualBinding],
    dialogue: Iterable[tuple[float, float]] = (),
) -> list[CutEffectState]:
    """What each cut effect does in ``recipe``. Of two that meet, the first in the list plays."""
    recipe = without_takes(recipe)
    found: list[CutEffectState] = []
    for group in cut_groups(groups):
        if group["placement"]["bypassed"]:
            found.append(CutEffectState(group["id"], "bypassed"))
            continue
        try:
            cut = resolve(
                recipe,
                group["placement"],
                taken=[state.cut for state in found if state.cut],
                dialogue=dialogue,
            )
        except CutBlocked as exc:
            found.append(CutEffectState(group["id"], "off", exc.code))
            continue
        take = _active_take(group)
        visual = visuals.get(take["asset_id"]) if take else None
        code = None
        if take is None:
            pass
        elif not cut.made_for(take):
            code = "take_stale"
        elif visual is None or visual.sha256 != take["sha256"]:
            code = "take_unavailable"
        elif not fits(cut, visual):
            code = "take_length"
        state = "placeholder" if take is None else "off" if code else "playing"
        found.append(CutEffectState(group["id"], state, code, cut))
    return found


# ── A Save ──────────────────────────────────────────────────────────────────────


def _played(groups: Iterable[Group]) -> list[Group]:
    """The groups whose take is no row of a lane: the compile has to be given its file."""
    groups = list(groups)
    return [*cut_groups(groups), *footage_changes.footage_groups(groups)]


def _take_rows(owner_id: uuid.UUID, item_id: uuid.UUID, groups: list[Group]) -> Select:
    ids = []
    for group in _played(groups):
        with contextlib.suppress(TypeError, ValueError):
            ids.append(uuid.UUID((_active_take(group) or {}).get("asset_id")))
    return select(PlanItemAsset).where(
        PlanItemAsset.id.in_(ids),
        PlanItemAsset.user_id == owner_id,
        PlanItemAsset.plan_item_id == item_id,
        PlanItemAsset.kind == "video",
        PlanItemAsset.status == "ready",
    )


def _binding(row: PlanItemAsset, *, wide: bool = False) -> PhoneVisualBinding | None:
    """A take's file, from the row the take was admitted with: no bytes are read in a Save."""
    width, height = (CANVAS_H, CANVAS_W) if wide else (CANVAS_W, CANVAS_H)
    try:
        return PhoneVisualBinding(
            media_id=str(row.id),
            gcs_path=row.gcs_path,
            generation=str(row.gcs_generation or ""),
            sha256=row.content_hash or "",
            byte_count=row.upload_size_bytes or 0,
            kind="video",
            duration_s=row.duration_s,
            width=width,
            height=height,
        )
    except ValidationError:
        return None


def _bindings(rows: Iterable[PlanItemAsset], groups: list[Group]) -> dict[str, PhoneVisualBinding]:
    wide = {
        (_active_take(group) or {}).get("asset_id")
        for group in footage_changes.footage_groups(groups)
        if group["placement"]["canvas"] == "landscape"
    }
    found = {str(row.id): _binding(row, wide=str(row.id) in wide) for row in rows}
    return {asset_id: binding for asset_id, binding in found.items() if binding is not None}


async def visuals_of(
    db: AsyncSession, owner_id: uuid.UUID, item_id: uuid.UUID, groups: list[Group]
) -> dict[str, PhoneVisualBinding]:
    """The files of the takes that play on a cut or over footage, by Visual."""
    if not _played(groups):
        return {}
    return _bindings(await db.scalars(_take_rows(owner_id, item_id, groups)), groups)


def visuals_of_sync(
    db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, groups: list[Group]
) -> dict[str, PhoneVisualBinding]:
    if not _played(groups):
        return {}
    return _bindings(db.scalars(_take_rows(owner_id, item_id, groups)), groups)


def stage_save(
    job: Any,
    variant_id: str,
    groups: list[Group],
    visuals: Mapping[str, PhoneVisualBinding],
    *,
    supported: bool,
) -> bool:
    """Put the groups a Save leaves where its compile finds them. True when that alone changes the
    video, so a Save of nothing else still renders. Edits without a cut effect, a change of footage
    or a grade are not touched.
    ``supported``: the app that saves names `effectGroups`."""
    plan = dict(job.assembly_plan or {})
    variants = list(plan.get("variants") or [])
    index = next((i for i, v in enumerate(variants) if v.get("variant_id") == variant_id), None)
    if index is None:
        return False
    variant = variants[index]
    stored = variant.get(effect_groups.KEY) or []
    recolored = clip_grades.changed(job, variant_id, stored, groups)
    on_cuts = _played(groups) or _played(stored) or STATE_FIELD in variant
    if not (on_cuts or recolored or clip_grades.grades(groups)):
        return False
    before = variant.get(STATE_FIELD) or {}
    staged = {k: v for k, v in variant.items() if k not in (effect_groups.KEY, STATE_FIELD)}
    if groups:
        staged[effect_groups.KEY] = groups
    if _played(groups):
        staged[STATE_FIELD] = {
            **before,
            "supported": supported,
            "visuals": [visual.model_dump(mode="json") for visual in visuals.values()],
        }
    variants[index] = staged
    job.assembly_plan = {**plan, "variants": variants}
    after = _plays(groups)
    return (
        recolored
        or footage_changes.plays(groups) != footage_changes.plays(stored)
        or after != _plays(stored)
        or bool(after and supported and before.get("supported") is False)
    )


def _plays(groups: list[Group]) -> list[tuple[Any, ...]]:
    return [
        (group["id"], group["placement"], group.get("active_take_id"))
        for group in cut_groups(groups)
        if not group["placement"]["bypassed"]
        and (group.get("active_take_id") or group["placement"].get("sound") == "fade")
    ]


@dataclass(frozen=True)
class Compiled:
    recipe: EditRecipeV2
    plain: EditRecipeV2
    states: list[CutEffectState]

    @property
    def plays(self) -> bool:
        return self.recipe is not self.plain

    def refused(self) -> Compiled:
        """The phone's own checks do not take the recipe with the effects: the plain cuts."""
        return Compiled(
            self.plain,
            self.plain,
            [
                replace(state, state="off", code="not_supported")
                if state.state == "playing"
                else state
                for state in self.states
            ],
        )

    def record(self, variant: dict[str, Any]) -> None:
        """What each effect did in this Save, on the video it saved."""
        if STATE_FIELD in variant:
            variant[STATE_FIELD]["states"] = [state.view(None) for state in self.states]


def compiled(job: Any, variant: dict[str, Any], recipe: EditRecipeV2) -> Compiled:
    """``recipe`` with the cut effects of ``variant`` that can play."""
    stage = variant.get(STATE_FIELD)
    if not isinstance(stage, dict):
        return Compiled(recipe, recipe, [])
    groups = variant.get(effect_groups.KEY) or []
    if code := _blocked(job, variant, supported=bool(stage.get("supported"))):
        off = [
            CutEffectState(group["id"], "bypassed")
            if group["placement"]["bypassed"]
            else CutEffectState(group["id"], "off", code)
            for group in cut_groups(groups)
        ]
        return Compiled(recipe, recipe, off)
    visuals = {
        visual.media_id: visual
        for visual in map(PhoneVisualBinding.model_validate, stage.get("visuals") or [])
    }
    found = states(recipe, groups, visuals, _captioned_lines(variant, recipe))
    takes = {group["id"]: _active_take(group) for group in cut_groups(groups)}
    played = [
        (state.group_id, state.cut, visuals[takes[state.group_id]["asset_id"]])
        for state in found
        if state.state == "playing"
    ]
    made = with_takes(recipe, played)
    fades = {g["id"] for g in cut_groups(groups) if g["placement"].get("sound") == "fade"}
    if any(
        state.group_id in fades and state.state in ("playing", "placeholder") for state in found
    ):
        made = with_music_faded(made)
    return Compiled(made, recipe, found)


def _blocked(job: Any, variant: dict[str, Any], *, supported: bool) -> str | None:
    if not settings.effect_groups_for(job.user_id):
        return "effect_groups_disabled"
    if not supported:
        return "unsupported_client"
    return None if scene_host(variant, job) == "montage" else "not_a_montage"


# ── The moves ───────────────────────────────────────────────────────────────────

# What of an unsaved edit decides where a cut is and what lies over it.
_LANES = (
    "timeline_slots",
    "text_elements",
    "visual_blocks",
    "phone_timed_cards",
    "orientation",
    "landscape_fit",
)


class _Edit:
    """The creator's Montage as it is now, with its unsaved draft."""

    def __init__(
        self, db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, *, supported: bool, lock: bool
    ) -> None:
        try:
            self.open = scene_placement.editable(db, owner_id, item_id, lock=lock)
        except scene_placement.PlacementRefused:
            raise CutEffectRefused("edit_unavailable") from None
        self.db = db
        self.language = thread_reply_language(self.open.thread)
        if code := _blocked(self.open.job, self.open.variant, supported=supported):
            raise CutEffectRefused(code, self.language)
        self.head = scene_placement._head(db, self.open, lock=lock)
        self.base = scene_placement.projected(db, self.open, self.head)
        self.groups: list[Group] = copy.deepcopy(self.base.projected.get(effect_groups.KEY) or [])

    def group(self, group_id: str) -> Group:
        for group in cut_groups(self.groups):
            if group["id"] == group_id:
                return group
        raise self.refusal("effect_group_missing")

    def refusal(self, code: str) -> CutEffectRefused:
        return CutEffectRefused(code, self.language)

    def dry_save(self, groups: list[Group]) -> Compiled:
        """What a Save of this edit would do with ``groups``, through the real Save on a copy, so
        the answer here and the video the creator gets cannot differ."""
        from app.kria.drafts import committed_document  # noqa: PLC0415
        from app.pipeline.intro_styles import detach  # noqa: PLC0415
        from app.routes import generative_jobs as gj  # noqa: PLC0415
        from app.services.device_render import device_status  # noqa: PLC0415

        job, key = detach(self.open.job), self.open.variant_key
        visuals = visuals_of_sync(self.db, self.open.job.user_id, self.open.item.id, groups)
        stage_save(job, key, groups, visuals, supported=True)
        payload = self.base.prior_payload or {}
        lanes = {**(payload.get("sections") or {}), **payload}
        saved = committed_document(
            state=self.open.thread.state or {},
            item=self.open.item,
            job=self.open.job,
            variant_key=key,
        ).editor_payload["sections"]
        body = {
            lane: lanes[lane]
            for lane in _LANES
            if lanes.get(lane) is not None and lanes[lane] != saved.get(lane)
        }
        if "timeline_slots" in body and lanes.get("deletions"):
            body["deletions"] = lanes["deletions"]
        version = payload.get("editor_state_version") or self.open.variant.get(
            "editor_state_version"
        )
        if version is not None:
            body["editor_state_version"] = version
        revision = gj._guided_v2_revision(job, self.open.variant)
        if revision is not None:
            body["guided_revision_number"] = revision["revision_number"]
        try:
            gj.prepare_editor_commit(
                job,
                key,
                gj.EditorCommitRequest.model_validate(
                    {**body, "base_generation": gj.variant_render_baseline(self.open.variant)}
                ),
                user_id=str(self.open.job.user_id),
                plan_item_id=str(self.open.item.id),
                visual_assets=self._visual_assets() if body.get("visual_blocks") else None,
                cut_effects_changed=True,
            )
        except (HTTPException, ValueError):
            raise self.refusal("edit_unavailable") from None
        variant = next(v for v in job.assembly_plan["variants"] if v.get("variant_id") == key)
        return compiled(job, variant, without_takes(device_status(job, key).request.recipe))

    def _visual_assets(self) -> dict[str, dict[str, Any]]:
        rows = self.db.scalars(
            select(PlanItemAsset).where(PlanItemAsset.plan_item_id == self.open.item.id)
        )
        fields = ("status", "gcs_path", "kind", "duration_s", "preview_gcs_path", "user_context")
        return {str(row.id): {name: getattr(row, name) for name in fields} for row in rows}

    def check(self, group: Group) -> CutEffectState:
        """``group`` in this edit, beside the others. Refuses it when its cut cannot hold it."""
        others = [other for other in self.groups if other["id"] != group["id"]]
        state = next(
            state
            for state in self.dry_save([*others, group]).states
            if state.group_id == group["id"]
        )
        if state.state == "off" and not state.needs_review:
            raise self.refusal(state.code)
        return state

    def write(self, label: str) -> Literal["busy"] | None:
        from app.kria.drafts import bootstrap_editor_payload  # noqa: PLC0415
        from app.routes.generative_jobs import variant_render_baseline  # noqa: PLC0415
        from app.services.intent_review_fence import thread_busy  # noqa: PLC0415

        edit = self.open
        if thread_busy(self.db, edit.thread.id):
            self.db.rollback()
            return scene_placement.BUSY
        payload = self.base.prior_payload or bootstrap_editor_payload(
            edit.job, edit.variant_key, variant_render_baseline(edit.variant)
        )
        payload = effect_groups.with_groups(payload, self.groups, edit.variant)
        scene_placement._write(self.db, edit, self.head, payload, words(label, self.language))
        self.db.commit()
        return None

    def checked(self, raw: Group) -> Group:
        try:
            return EffectGroup.model_validate(raw).model_dump(mode="json", exclude_none=True)
        except ValidationError:
            raise self.refusal("effect_group_invalid") from None


def add_cut_effect(
    db: Session,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    *,
    left_slot_id: str,
    right_slot_id: str,
    duration_s: float,
    balance: float = 0.5,
    supported: bool,
) -> dict[str, Any] | Literal["busy"]:
    """A new effect on the cut between two clips, without a take: the plain cut plays until one is
    accepted. Returns `CutEffectState.view`. Every function here raises `CutEffectRefused`, and
    commits its one draft revision; ``supported`` is whether the creator's app names
    `effectGroups`."""
    edit = _Edit(db, owner_id, item_id, supported=supported, lock=True)
    if len(edit.groups) >= MAX_GROUPS:
        raise edit.refusal("too_many_groups")
    group = edit.checked(
        {
            "id": f"cut-{uuid.uuid4()}",
            "version": VERSION,
            "kind": "cut_effect",
            "placement": {
                "type": "cut",
                "left_slot_id": left_slot_id,
                "right_slot_id": right_slot_id,
                "duration_s": duration_s,
                "balance": balance,
            },
            "children": [{"id": "picture", "role": "picture"}],
        }
    )
    state = edit.check(group)
    edit.groups.append(group)
    return edit.write("added") or state.view(edit.language)


def change_cut_effect(
    db: Session,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    *,
    group_id: str,
    duration_s: float | None = None,
    balance: float | None = None,
    bypassed: bool | None = None,
    supported: bool,
) -> dict[str, Any] | Literal["busy"]:
    """Another length, balance or bypass; None keeps what is there. A new length or balance needs a
    new take, so the state it returns may ask for a review."""
    edit = _Edit(db, owner_id, item_id, supported=supported, lock=True)
    group = edit.group(group_id)
    asked = {"duration_s": duration_s, "balance": balance, "bypassed": bypassed}
    asked = {key: value for key, value in asked.items() if value is not None}
    changed = edit.checked({**group, "placement": {**group["placement"], **asked}})
    state = edit.check(changed)
    if changed == group:
        db.rollback()
        return state.view(edit.language)
    edit.groups[edit.groups.index(group)] = changed
    return edit.write("changed") or state.view(edit.language)


def remove_cut_effect(
    db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, *, group_id: str, supported: bool
) -> Literal["busy"] | None:
    edit = _Edit(db, owner_id, item_id, supported=supported, lock=True)
    edit.groups.remove(edit.group(group_id))
    return edit.write("removed")


def cut_effect_views(
    db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, *, supported: bool
) -> list[dict[str, Any]]:
    """What each cut effect of the open edit does and why, as a Save would leave it now."""
    edit = _Edit(db, owner_id, item_id, supported=supported, lock=False)
    if not cut_groups(edit.groups):
        return []
    return [state.view(edit.language) for state in edit.dry_save(edit.groups).states]


@dataclass(frozen=True)
class BoundaryFrame:
    media_id: str
    source_s: float
    picture: dict[str, Any]
    """How the phone draws it: ``source_crop``, ``transform``, ``dim`` and so on, and ``canvas``."""


@dataclass(frozen=True)
class BoundaryFrames:
    """What a take for a cut is made from. It starts on ``start`` and ends on ``end``.

    ``metadata`` belongs in ``submit_video_job(metadata={"effect_group": {...}})``: without the
    digest a take is stale at once, and ``frames`` makes the stored copy exactly as long as the
    effect needs, which no whole number of paid seconds is."""

    start: BoundaryFrame
    end: BoundaryFrame
    seconds: int
    metadata: dict[str, Any]


def boundary_frames(
    db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, *, group_id: str, supported: bool
) -> BoundaryFrames:
    edit = _Edit(db, owner_id, item_id, supported=supported, lock=False)
    group = edit.group(group_id)
    on = {**group, "placement": {**group["placement"], "bypassed": False}}
    cut = edit.check(on).cut
    return BoundaryFrames(
        start=_boundary(cut.before),
        end=_boundary(cut.after),
        seconds=math.ceil(cut.frames / FPS),
        metadata={"id": group_id, "input_sha256": [cut.digest], "frames": cut.take_frames},
    )


def _boundary(anchor: Anchor) -> BoundaryFrame:
    return BoundaryFrame(anchor.media_id, anchor.source_s, json.loads(anchor.look))
