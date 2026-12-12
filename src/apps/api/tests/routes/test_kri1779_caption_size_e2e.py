"""KRI-1779 end to end (Tadic, #prs 2026-12-07): build 2207 keeps chat at 160 px, and the new
build's 240 px survives the chat draft, Save, reopen and the export recipe.

Build 2207 shipped client protocol `EDITORIAL_LAYOUTS_PROTOCOL` (#2724); the larger caption sizes
need `LARGE_CAPTION_SIZE_PROTOCOL`. Every hop here is the real one: the real routes (owner check,
the editor Save, the status read the editor reopens from, the device-render read the phone exports
from), real PostgreSQL and the real phone caption compile. Only auth (the dev-login stand-in) is
replaced. Chat is the copilot's own parse of a model reply (`parse_ops_without_model`, no model
call) under the sending build, bound the way the chat worker binds it (`tasks/kria_runtime.py`),
then the staged edit is saved through the route like the phone saves an approved chat edit.

The iPhone preview compiles captions itself; its side of the round trip (240 px drawn, saved and
reopened) is `CaptionAnimationTests.testTheLargestCaptionSizeSurvivesPreviewSaveAndReopen`
(KriaTests, CI only). Talking captions are shown one row at a time in the preview and the export
alike. The new build also names `captionPieces` (KRI-1778), as the app does, so a cue too wide for
one row is shown in one-row pieces at the size asked, and only a word too wide on its own is drawn
smaller. Older builds keep KRI-1570 (the whole cue shrunk to one row).

Failure modes, written before the tests:
  F1  build 2207 (or a message that names no build) asks chat for 240: the draft, the Save, the
      reopened edit or the export goes past 160, which its slider and pinch cannot show or undo.
  F2  the new build asks chat for 240: the draft, the Save, the reopened edit, the next chat turn
      or the export cuts it back to 160.
  F3  the new build's editor Save of 240 is refused or stored smaller.
  F4  reopen: the edit the editor reloads (`GET /generative-jobs/{id}/status`) or the next chat
      turn's snapshot no longer says 240.
  F5  export: the recipe the phone renders (`GET /me/jobs/{id}/device-render`) draws a caption
      that fits one row at 240 smaller than 240.
  F6  a cue too wide for one row at 240 loses a word, puts a piece on more than one row, draws a
      piece that fits at 240 smaller, or draws any piece above the pick.
  F7  a size the editor offered before (78) changes on its way to the export.
  F8  the checks above cannot fail: they pass with the bug they guard put back. Negative controls:
      with the phone compile's top back at 160 the export check reads 160, and with the chat gate
      opened one build early build 2207's draft reads 240.

Build 2219 (Tadic's follow-up, #prs), the TestFlight app in creators' hands: client protocol
`CAPTION_PIECES_PROTOCOL` (74) naming `captionPieces` (`Services.swift` at e80e7c8). It previews
one-row caption pieces but its size slider and pinch still stop at 160. Every request below sends
its protocol and features as that build does, never derived from the protocol number. Failure
modes, written before the tests:
  F10 a gate that reads `captionPieces` or protocol 74 instead of `LARGE_CAPTION_SIZE_PROTOCOL`
      lets build 2219's chat ask for 240 past 160 in the draft, the Save, the reopened edit, the
      next chat turn or the export.
  F11 its `captionPieces` is lost on a hop (the helper used to name it only from 75 up), so the
      check runs KRI-1570's whole-cue shrink instead of the pieces build 2219 previews, and passes
      without ever exercising that build's path.
  F12 the split cue at 160 loses or reorders a word, puts a piece on two rows, draws a piece that
      fits at 160 smaller than 160, or draws any piece above 160.
  F13 the 240 control stops reaching 240, so the 160 check passes because nothing reaches 240.
  F14 the 160 check cannot fail: with the chat gate opened at 74 its draft and export read 240.

Build 2219 saving a 240 px edit (Tadic, #prs 2026-12-12): the new build leaves a 240 px caption
edit, then the creator opens it in build 2219 and saves something else. Build 2219 loads the edit
from `GET /generative-jobs/{id}/status` (a non-guided variant reads no timeline) and its Save sends
only the sections it changed (`commitRequest` at e80e7c8). A caption change sends the whole
caption section it loaded (`normalizedCaptionMeta`: `caption_size_px` and the other aliases, never
clamped on load; only its slider and pinch clamp to 160). Failure modes, written before the test:
  F15 a Save that sends no caption section (retyped title text) resets or cuts the caption size.
  F16 a caption colour change, which echoes the loaded 240 back from protocol 74, is refused (422)
      by a bound or a protocol gate that still stops at 160, so build 2219 cannot save at all.
  F17 that echo is stored smaller than 240 (a clamp to the sending build's chat top on Save).
  F18 after either Save the reopened edit, the next chat turn (by build 2219 or the new build) or
      the recipe either build exports reads less than 240, or the split cue loses its 240 pieces.
  F19 the check cannot fail: with build 2219 echoing its slider's 160 top, every hop reads 160.
"""

from __future__ import annotations

import copy
import uuid
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError

from app.auth import get_current_user, get_current_user_or_synthetic
from app.cli import intro_styles_fixtures as fx
from app.config import settings
from app.database import sync_engine, sync_session
from app.main import app
from app.models import ContentPlan, Job, Persona, PlanItem, User
from app.pipeline.phone_captions import SINGLE_LINE_MIN_PX
from app.routes import generative_jobs as gj
from app.services import client_protocol
from app.services.client_protocol import (
    CAPTION_PIECES_FEATURE,
    CAPTION_PIECES_PROTOCOL,
    EDITORIAL_LAYOUTS_PROTOCOL,
    LARGE_CAPTION_SIZE_PROTOCOL,
    bind_sending_build,
    unbind_sending_build,
)
from app.services.editor_limits import CAPTION_SIZE_EARLIER_MAX_PX, CAPTION_SIZE_MAX_PX
from app.services.phone_rollout import stamped_client_protocol

_database_name = make_url(settings.database_url).database or ""
if not _database_name.endswith("_test"):
    pytest.skip(f"refusing to write fixtures to {_database_name!r}", allow_module_level=True)
try:
    with sync_engine.connect() as _probe:
        _probe.execute(text("SELECT 1"))
except (OperationalError, OSError) as exc:
    pytest.skip(f"test PostgreSQL unavailable: {exc!r}", allow_module_level=True)

pytest.importorskip("skia")


@dataclass(frozen=True)
class Build:
    """What an app build sends: `X-Kria-Client-Protocol` and `X-Kria-Client-Features`."""

    protocol: int | None
    features: tuple[str, ...] = ()


# `KriaClientProtocolContract.features`, named by build 2219 (`Services.swift` at e80e7c8) and by
# the new build alike.
APP_FEATURES = (
    "speakerSections",
    "montageLayouts",
    "sceneSets",
    "sceneSegments",
    "sceneAlpha",
    "visualLibraryEditing",
    "visualSourceCrop",
    CAPTION_PIECES_FEATURE,
)
# Build 2207 (#2724, editorial layouts) names no `captionPieces`. Build 2219, on TestFlight, is
# KRI-1778's protocol and names it, but its slider stops at 160. The new build shows 240; it differs
# from build 2219 only in its protocol.
BUILD_2207 = Build(EDITORIAL_LAYOUTS_PROTOCOL)
NO_BUILD = Build(None)
BUILD_2219 = Build(CAPTION_PIECES_PROTOCOL, APP_FEATURES)
NEW_BUILD = Build(LARGE_CAPTION_SIZE_PROTOCOL, APP_FEATURES)
VARIANT = "subtitled"
# "Hey" fits one row at the top size. "Hello everyone" does not: the new build shows "Hello", then
# "everyone", which is too wide on its own at 240.
SHORT, LONG = "Hey", "Hello everyone"
CUES = [
    {"text": SHORT, "start_s": 0.0, "end_s": 1.5},
    {"text": LONG, "start_s": 1.5, "end_s": 3.0},
]
ASK = "make the captions as big as they go"


@pytest.fixture(autouse=True)
def _flags(monkeypatch):
    from app.limiter import limiter

    for key, value in fx.flag_overrides().items():
        monkeypatch.setattr(settings, key, value)
    limiter.reset()
    yield
    limiter.reset()


class Seeded:
    """A phone Talking edit as the worker leaves it (the real builders), owned by a fresh user."""

    def __init__(self, job_id: uuid.UUID):
        job, variant_id, _rows = fx.talking_job(job_id=job_id)
        assert variant_id == VARIANT
        plan = copy.deepcopy(job.assembly_plan)
        plan["variants"][0]["caption_cues"] = copy.deepcopy(CUES)
        self.owner, self.plan_id, self.persona_id, self.item_id = (uuid.uuid4() for _ in range(4))
        self.job_id = job.id
        with sync_session() as db:
            db.add(User(id=self.owner, email=f"{self.owner}@kri1779.test"))
            db.flush()
            db.add(
                Persona(id=self.persona_id, user_id=self.owner, persona_status="ready", persona={})
            )
            db.flush()
            db.add(ContentPlan(id=self.plan_id, user_id=self.owner, persona_id=self.persona_id))
            db.flush()
            db.add(
                PlanItem(
                    id=self.item_id,
                    content_plan_id=self.plan_id,
                    position=1,
                    idea="caption sizes",
                    item_status="ready",
                )
            )
            db.flush()
            db.add(
                Job(
                    id=job.id,
                    user_id=self.owner,
                    mode="content_plan",
                    status="awaiting_device",
                    raw_storage_path="test-only",
                    content_plan_item_id=self.item_id,
                    content_plan_ownership_epoch=0,
                    assembly_plan=plan,
                    all_candidates={},
                )
            )
            db.flush()
            db.get(PlanItem, self.item_id).current_job_id = job.id
            db.commit()

    def job(self):
        with sync_session() as db:
            job = db.get(Job, self.job_id)
            db.expunge(job)
            return job

    def variant(self) -> dict:
        return next(v for v in self.job().assembly_plan["variants"] if v["variant_id"] == VARIANT)

    def cleanup(self) -> None:
        with sync_session() as db:
            db.execute(
                text("UPDATE plan_items SET current_job_id = NULL WHERE id = :i"),
                {"i": self.item_id},
            )
            db.execute(delete(Job).where(Job.id == self.job_id))
            db.execute(delete(PlanItem).where(PlanItem.content_plan_id == self.plan_id))
            db.execute(delete(ContentPlan).where(ContentPlan.id == self.plan_id))
            db.execute(delete(Persona).where(Persona.id == self.persona_id))
            db.execute(delete(User).where(User.id == self.owner))
            db.commit()


@pytest.fixture
def make(request):
    import contextlib

    made: list[Seeded] = []
    stack = contextlib.ExitStack()

    def build() -> tuple[Seeded, TestClient]:
        job_id = uuid.uuid5(uuid.NAMESPACE_URL, f"kri1779/{request.node.nodeid}/{len(made)}")
        seeded = Seeded(job_id)
        made.append(seeded)
        owner = SimpleNamespace(id=seeded.owner, email="x@kri1779.test")
        app.dependency_overrides[get_current_user] = lambda: owner
        app.dependency_overrides[get_current_user_or_synthetic] = lambda: owner
        return seeded, stack.enter_context(TestClient(app, raise_server_exceptions=True))

    yield build
    stack.close()
    app.dependency_overrides.clear()
    for seeded in made:
        seeded.cleanup()


def _headers(build: Build) -> dict[str, str]:
    """The protocol and features ``build`` sends, each as that build names it."""
    headers = {}
    if build.protocol is not None:
        headers["X-Kria-Client-Protocol"] = str(build.protocol)
    if build.features:
        headers["X-Kria-Client-Features"] = ",".join(build.features)
    return headers


def _save(client: TestClient, seeded: Seeded, body: dict[str, Any], build: Build) -> None:
    response = client.post(
        f"/plan-items/{seeded.item_id}/variants/{VARIANT}/editor-commit",
        json={"base_generation": gj.variant_render_baseline(seeded.variant()), **body},
        headers=_headers(build),
    )
    assert response.status_code == 200, response.text


def _chat(client: TestClient, seeded: Seeded, size: int, build: Build) -> int:
    """Chat asked for ``size`` by ``build``: stage it, save it like the phone saves an approved
    chat edit, and return the size the staged draft carried (what the phone previews)."""
    from app.kria.plan_review import parse_ops_without_model
    from app.services.kria_editor_ops import (
        build_editor_snapshot,
        compile_editor_ops,
        project_editor_draft,
    )

    sender = bind_sending_build(stamped_client_protocol(build.protocol))
    try:
        job = seeded.job()
        base = project_editor_draft(seeded.variant(), {}, job)
        snapshot = build_editor_snapshot(job, base)
        raw = [{"op": "set_caption_meta", "patch": {"size_px": size}}]
        ops, rejection = parse_ops_without_model(raw, snapshot, ASK)
        assert ops, rejection
        compiled = compile_editor_ops(job, base, ops)
    finally:
        unbind_sending_build(sender)
    staged = compiled.payload.caption_meta
    assert staged is not None and staged.size_px is not None
    body = compiled.payload.model_dump(mode="json", exclude_unset=True, exclude={"base_generation"})
    _save(client, seeded, body, build)
    return staged.size_px


def _reopened_size(client: TestClient, seeded: Seeded) -> Any:
    """The caption size of the edit the editor reloads after Save."""
    response = client.get(f"/generative-jobs/{seeded.job_id}/status")
    assert response.status_code == 200, response.text
    [variant] = [v for v in response.json()["variants"] if v["variant_id"] == VARIANT]
    return variant.get("caption_size_px")


def _next_turn_size(seeded: Seeded, build: Build) -> Any:
    """The caption size the next chat turn reads from its snapshot."""
    from app.services.kria_editor_ops import build_editor_snapshot, project_editor_draft

    sender = bind_sending_build(stamped_client_protocol(build.protocol))
    try:
        job = seeded.job()
        snapshot = build_editor_snapshot(job, project_editor_draft(seeded.variant(), {}, job))
    finally:
        unbind_sending_build(sender)
    return snapshot["captions"]["meta"]["size_px"]


def _exported(
    client: TestClient, seeded: Seeded, build: Build = NEW_BUILD
) -> dict[str, list[dict[str, Any]]]:
    """``{cue text: [runs]}`` of the caption layers in the recipe ``build``'s phone exports, in
    the order they play."""
    response = client.get(
        f"/me/jobs/{seeded.job_id}/device-render",
        params={"variant_id": VARIANT},
        headers=_headers(build),
    )
    assert response.status_code == 200, response.text
    layers = response.json()["request"]["recipe"]["text_layers"]
    drawn: dict[str, list[dict[str, Any]]] = {}
    for layer in sorted(layers, key=lambda layer: layer["start"]):
        if layer["id"].startswith("caption-"):
            runs = layer["runs"]
            drawn.setdefault(" ".join(run["text"] for run in runs), []).extend(runs)
    return drawn


def _drawn_size(client: TestClient, seeded: Seeded, build: Build = NEW_BUILD) -> float:
    [size] = {run["font_size"] for run in _exported(client, seeded, build)[SHORT]}
    return size


def _assert_split_cue(drawn: dict[str, list[dict[str, Any]]], size: int) -> float:
    """F6/F12: the cue too wide for one row at ``size`` is shown in one-row pieces (a piece's key
    is its words), every word kept in the order it plays; the piece that fits is drawn at
    ``size`` and the word too wide on its own smaller, never above. Returns that word's size."""
    pieces = [key for key in drawn if key != SHORT]
    assert pieces == LONG.split()
    for piece in pieces:
        assert len({round(run["baseline_y"], 3) for run in drawn[piece]}) == 1
    assert {run["font_size"] for run in drawn["Hello"]} == {size}
    [everyone] = {run["font_size"] for run in drawn["everyone"]}
    assert SINGLE_LINE_MIN_PX <= everyone < size
    return everyone


@pytest.mark.parametrize("build", [BUILD_2207, NO_BUILD], ids=["build-2207", "no-build"])
def test_build_2207_chat_stays_at_160_from_the_ask_to_the_export(make, build):
    """F1: the old build's chat ask past 160 is held at 160 at every hop."""
    seeded, client = make()
    staged = _chat(client, seeded, CAPTION_SIZE_MAX_PX, build)
    assert (
        staged,
        _reopened_size(client, seeded),
        _next_turn_size(seeded, build),
        _drawn_size(client, seeded, build if build.protocol is not None else BUILD_2207),
    ) == (CAPTION_SIZE_EARLIER_MAX_PX,) * 4


def test_build_2219_chat_stays_at_160_and_its_split_cue_keeps_every_word(make):
    """F10-F12: build 2219 (protocol 74 naming `captionPieces`) replays the 240 control's chat ask
    (no model call). The draft, the Save, the reopened edit, the next chat turn and the recipe its
    phone exports all hold 160, and the cue too wide for one row is drawn in that build's one-row
    pieces (F11: not KRI-1570's whole cue on one row), every word in order."""
    seeded, client = make()
    staged = _chat(client, seeded, CAPTION_SIZE_MAX_PX, BUILD_2219)
    assert (
        staged,
        _reopened_size(client, seeded),
        _next_turn_size(seeded, BUILD_2219),
        _drawn_size(client, seeded, BUILD_2219),
    ) == (CAPTION_SIZE_EARLIER_MAX_PX,) * 4
    _assert_split_cue(_exported(client, seeded, BUILD_2219), CAPTION_SIZE_EARLIER_MAX_PX)


def test_the_new_build_chat_reaches_240_from_the_ask_to_the_export(make):
    """F2, F4, F5, F13: the same ask by the new build (protocol 75 naming `captionPieces`, build
    2219's features) keeps 240 at every hop, its split cue in 240 px pieces: the control for F1
    and for build 2219."""
    seeded, client = make()
    staged = _chat(client, seeded, CAPTION_SIZE_MAX_PX, NEW_BUILD)
    assert (
        staged,
        _reopened_size(client, seeded),
        _next_turn_size(seeded, NEW_BUILD),
        _drawn_size(client, seeded),
    ) == (CAPTION_SIZE_MAX_PX,) * 4
    _assert_split_cue(_exported(client, seeded), CAPTION_SIZE_MAX_PX)


def test_the_new_build_editor_save_of_240_survives_reopen_and_export(make):
    """F3-F7: the editor's own Save at the top, then back to a size it offered before."""
    seeded, client = make()
    _save(client, seeded, {"caption_meta": {"size_px": CAPTION_SIZE_MAX_PX}}, NEW_BUILD)
    assert _reopened_size(client, seeded) == CAPTION_SIZE_MAX_PX
    assert _next_turn_size(seeded, NEW_BUILD) == CAPTION_SIZE_MAX_PX
    drawn = _exported(client, seeded)
    assert {run["font_size"] for run in drawn[SHORT]} == {CAPTION_SIZE_MAX_PX}
    _assert_split_cue(drawn, CAPTION_SIZE_MAX_PX)

    _save(client, seeded, {"caption_meta": {"size_px": 78}}, NEW_BUILD)
    assert _reopened_size(client, seeded) == 78
    assert _drawn_size(client, seeded) == 78  # F7


def test_negative_control_the_export_check_sees_a_size_cut_back_to_160(make, monkeypatch):
    """F8: with the phone compile's top as it was before KRI-1779, the export check reads 160."""
    from app.pipeline import phone_captions

    monkeypatch.setattr(phone_captions, "CAPTION_SIZE_MAX_PX", CAPTION_SIZE_EARLIER_MAX_PX)
    seeded, client = make()
    _save(client, seeded, {"caption_meta": {"size_px": CAPTION_SIZE_MAX_PX}}, NEW_BUILD)
    assert _reopened_size(client, seeded) == CAPTION_SIZE_MAX_PX
    assert _drawn_size(client, seeded) == CAPTION_SIZE_EARLIER_MAX_PX


@pytest.mark.parametrize("build", [BUILD_2207, BUILD_2219], ids=["build-2207", "build-2219"])
def test_negative_control_an_older_build_check_sees_a_gate_opened_early(make, monkeypatch, build):
    """F8, F14: with the chat gate at the older build's protocol, its draft and export read 240."""
    monkeypatch.setattr(client_protocol, "LARGE_CAPTION_SIZE_PROTOCOL", build.protocol)
    seeded, client = make()
    assert _chat(client, seeded, CAPTION_SIZE_MAX_PX, build) == CAPTION_SIZE_MAX_PX
    assert _drawn_size(client, seeded, build) == CAPTION_SIZE_MAX_PX


_BUILD_2219_CAPTION_ALIASES = (
    ("enabled", ("captions_enabled",)),
    ("style", ("voiceover_caption_style", "caption_style")),
    ("font", ("voiceover_caption_font", "caption_font")),
    ("font_set", ("caption_font_user_edited",)),
    ("size_px", ("caption_size_px",)),
    ("color", ("caption_text_color", "caption_color")),
    ("highlight_color", ("caption_highlight_color",)),
    ("stroke_width", ("caption_stroke_width",)),
    ("shadow_enabled", ("caption_shadow_enabled",)),
    ("appearance", ("caption_editor_style",)),
    ("shape", ("caption_shape",)),
    ("animation_phases", ("caption_animation_phases",)),
    ("translation", ("caption_translation",)),
)


RETITLED = "Saved by build 2219"


def _build_2219_variant(client: TestClient, seeded: Seeded) -> dict[str, Any]:
    """The edit build 2219 opens: the status variant it reads with its own headers."""
    response = client.get(f"/generative-jobs/{seeded.job_id}/status", headers=_headers(BUILD_2219))
    assert response.status_code == 200, response.text
    [variant] = [v for v in response.json()["variants"] if v["variant_id"] == VARIANT]
    return variant


def _build_2219_caption_section(client: TestClient, seeded: Seeded) -> dict[str, Any]:
    """The caption section build 2219 loads and echoes on a caption Save: its
    `normalizedCaptionMeta` (`NativeEditorDocument.swift` at e80e7c8) over the status variant it
    reads, nested `caption_meta` first, then each variant alias, values as read (no clamp)."""
    variant = _build_2219_variant(client, seeded)
    nested = variant.get("caption_meta") if isinstance(variant.get("caption_meta"), dict) else {}
    section = dict(nested)
    for key, aliases in _BUILD_2219_CAPTION_ALIASES:
        for source in (nested, variant):
            found = next((source[k] for k in (key, *aliases) if k in source), None)
            if found is not None:
                section[key] = found
                break
    return section


def _assert_holds(client: TestClient, seeded: Seeded, size: int) -> None:
    """F18: every hop after the Save reads ``size``."""
    assert _reopened_size(client, seeded) == size
    assert _next_turn_size(seeded, BUILD_2219) == size
    assert _next_turn_size(seeded, NEW_BUILD) == size
    for build in (BUILD_2219, NEW_BUILD):
        drawn = _exported(client, seeded, build)
        assert {run["font_size"] for run in drawn[SHORT]} == {size}
        _assert_split_cue(drawn, size)


@pytest.mark.parametrize("made_by", ["chat", "editor"])
def test_build_2219_unrelated_save_keeps_a_240_draft_at_240(make, made_by):
    """F15-F18: a 240 px edit made by the new build (its chat, or its own slider Save) survives
    two unrelated Saves from build 2219: retyped title text (no caption section), then a caption
    colour change that echoes the whole caption section it loaded, 240 included."""
    seeded, client = make()
    if made_by == "chat":
        assert _chat(client, seeded, CAPTION_SIZE_MAX_PX, NEW_BUILD) == CAPTION_SIZE_MAX_PX
    else:
        _save(client, seeded, {"caption_meta": {"size_px": CAPTION_SIZE_MAX_PX}}, NEW_BUILD)
    _assert_holds(client, seeded, CAPTION_SIZE_MAX_PX)

    rows = _build_2219_variant(client, seeded)["text_elements"]
    assert rows and all(row["text"] != RETITLED for row in rows)
    rows[0]["text"] = RETITLED
    _save(client, seeded, {"text_elements": rows}, BUILD_2219)  # F15
    assert seeded.variant()["text_elements"][0]["text"] == RETITLED
    _assert_holds(client, seeded, CAPTION_SIZE_MAX_PX)

    echoed = _build_2219_caption_section(client, seeded)
    assert echoed["size_px"] == CAPTION_SIZE_MAX_PX  # build 2219 loads 240 as it is
    _save(client, seeded, {"caption_meta": {**echoed, "color": "#FFD400"}}, BUILD_2219)  # F16
    assert seeded.variant()["caption_text_color"] == "#FFD400"
    _assert_holds(client, seeded, CAPTION_SIZE_MAX_PX)  # F17, F18


def test_negative_control_the_2219_save_check_sees_a_size_cut_to_160(make):
    """F19: had build 2219 sent its slider's top instead of the 240 it loaded, every hop the
    test above checks reads 160, so that test fails on a cut."""
    seeded, client = make()
    _save(client, seeded, {"caption_meta": {"size_px": CAPTION_SIZE_MAX_PX}}, NEW_BUILD)
    echoed = _build_2219_caption_section(client, seeded)
    echoed["size_px"] = min(echoed["size_px"], CAPTION_SIZE_EARLIER_MAX_PX)
    _save(client, seeded, {"caption_meta": {**echoed, "color": "#FFD400"}}, BUILD_2219)
    _assert_holds(client, seeded, CAPTION_SIZE_EARLIER_MAX_PX)
