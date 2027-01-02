"""The illustrated opening of a Montage, from the two frames to the recipe her phone renders
(KRI-1828). The provider is the fake one; the routes, the paid operation with its stored copy, the
draft, the Save and the recipe compiler are real. Each number is a row of "What can go wrong" in
docs/pipelines/illustrated-intro.md."""

from __future__ import annotations

import copy
import hashlib
import subprocess
import uuid
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from app import storage
from app.config import settings
from app.database import sync_session
from app.models import Job, PlanItem
from app.routes.generative_jobs import TimelineSlotEdit
from app.schemas import edit_proposal
from app.services import effect_group_edits, effect_groups, illustrated_intro
from app.services.client_protocol import CLIP_GRADE_PROTOCOL
from app.services.device_render import device_status
from tests.kria import cutaway_chain
from tests.kria import effect_group_chain as phone
from tests.kria.test_clip_grades_postgres import draws_grades
from tests.routes import test_scene_montage as montage
from tests.services.scene_harness import require_test_database

require_test_database()

FRAME = 1 / 30
SHOWS_IT = f"{phone.NEW_BUILD},sceneClips"
LOOK = {
    "source_object": "the gelato cup",
    "texture": "melting swirl",
    "medium": "loose blue ink lines",
    "destination": "a steep Lisbon street",
}
START = {"media_id": "clip-1", "source_s": 2.0, "zoom": 1.91, "center_x": 0.55, "center_y": 0.52}
WORDS = {
    "en": {"title": "Lisboa", "subtitle": "THE GELATO RUN"},
    "tr": {"title": "Lizbon", "subtitle": "DONDURMA PEŞİNDE"},
}
ORDINARY = {
    **{"id": "guided-title", "text": "Match day", "role": "generative_intro"},
    **{"start_s": 0.0, "end_s": 2.0, "x_frac": 0.5, "y_frac": 0.2, "position": "custom"},
}


@pytest.fixture(scope="module")
def footage(tmp_path_factory) -> bytes:
    """Ten seconds whose brightness names the frame: frame ``n`` is ``16 + n * 0.6``."""
    path = tmp_path_factory.mktemp("footage") / "clip.mp4"
    subprocess.run(
        [
            *("ffmpeg", "-v", "error", "-f", "lavfi"),
            *("-i", "color=black:s=272x480:r=30:d=10,format=yuv420p"),
            *("-vf", "geq=lum='16+N*0.6':cb=128:cr=128", "-c:v", "libx264", "-crf", "8"),
            *("-preset", "ultrafast", "-colorspace", "bt709", "-color_primaries", "bt709"),
            *("-color_trc", "bt709", str(path)),
        ],
        check=True,
    )
    return path.read_bytes()


@pytest.fixture(params=["portrait", "landscape"])
def shape(request) -> str:
    return request.param


@pytest.fixture
def world(monkeypatch, footage):  # noqa: ANN001, ANN201
    yield from _world(monkeypatch, footage, "portrait")


@pytest.fixture
def shaped(monkeypatch, footage, shape):  # noqa: ANN001, ANN201
    yield from _world(monkeypatch, footage, shape)


def _world(monkeypatch, footage: bytes, shape: str):  # noqa: ANN001, ANN202
    built = cutaway_chain.start(monkeypatch, keep=None)
    for name in (
        *("phone_rendering_enabled", "guided_story_editor_v2_enabled", "kria_guided_timeline_ops"),
        *("edit_transitions_enabled", "phone_editor_media_enabled", "visual_blocks_enabled"),
        *("phone_timed_cards_enabled", "sound_effects_enabled"),
    ):
        monkeypatch.setattr(settings, name, True)
    monkeypatch.setattr(
        settings,
        "phone_render_verified_features",
        sorted(
            {*settings.phone_render_verified_features}
            | {"musicBed", "crossfade", "authoredText", "positionedText", "animatedText"}
            | {"soundEffects", "sourceCrop"}
        ),
    )
    monkeypatch.setattr(settings, "scene_clips_min_client_protocol", built.protocol)
    monkeypatch.setattr(settings, "scene_clips_user_ids", ["*"])
    monkeypatch.setattr(phone, "VARIANT", montage.VARIANT)
    phone.allow_editing(monkeypatch)
    phone.switch_on(built, monkeypatch)
    built.features, built.photos, built.proxy = SHOWS_IT, {}, None
    store = phone.bucket(monkeypatch)
    download = storage.download_generation_to_file

    def fetch(path: str, local: str, *, generation: str, **options: Any) -> None:
        if "analysis-proxy" in path:
            assert generation == "123"
            Path(local).write_bytes(built.proxy or footage)
            return
        if path in built.photos:
            Path(local).write_bytes(built.photos[path])
            return
        download(path, local, generation=generation, **options)

    def metadata(path: str) -> Any:
        if "analysis-proxy" in path:
            return storage.ObjectMetadata(path, "123", None, 1000, "video/mp4")
        return store.metadata(path)

    monkeypatch.setattr(storage, "download_generation_to_file", fetch)
    monkeypatch.setattr(storage, "object_metadata", metadata)
    with monkeypatch.context() as wide:
        if shape == "landscape":
            snapshot = partial(edit_proposal.EditProposalSnapshot, output_orientation="landscape")
            wide.setattr(edit_proposal, "EditProposalSnapshot", snapshot)
        pin(built)
    built.store = store
    yield built
    cutaway_chain.finish(built)


def pin(world: Any, durations: tuple[float, ...] = (4.0, 4.0, 4.0), **options: Any) -> None:
    montage._pin(world.edit, durations=durations, **options)
    with sync_session() as db:
        guided = db.get(Job, world.edit.job_id).assembly_plan["guided_edit"]
        db.get(PlanItem, world.edit.item_id).clip_assignments = [
            {"media_id": row["media_id"], "gcs_path": row["gcs_path"], "kind": row["kind"]}
            for row in guided["media_identities"]
        ]
        db.commit()


# ── What the phone asks ─────────────────────────────────────────────────────────


def ask(world: Any, path: str = "", body: dict | None = None, method: str = "POST") -> Any:
    return world.http(
        method,
        f"/plan-items/{world.edit.item_id}/illustrated-intro{path}",
        json=body,
        headers={"X-Kria-Client-Protocol": str(world.protocol)},
    )


def ok(answer: Any) -> dict[str, Any]:
    assert answer.status_code == 200, answer.text
    return answer.json()


def refused(answer: Any) -> str:
    assert answer.status_code in (404, 409, 422, 426), (answer.status_code, answer.text)
    detail = answer.json()["detail"]
    assert detail["message"]
    return detail["code"]


def request(placement: str = "insert", **changes: Any) -> dict[str, Any]:
    return {"placement": placement, "start": START, "look": LOOK, **changes}


def order(world: Any, asked: dict[str, Any], offer: dict[str, Any]) -> Any:
    named = {key: offer[key] for key in ("version", "attempt", "approved_digest")}
    return ask(world, "/takes", {**asked, **named})


def make(world: Any, placement: str = "insert", **changes: Any) -> str:
    asked = request(placement, **changes)
    bought = ok(order(world, asked, ok(ask(world, "/quote", asked))))
    world.work()
    phone.posters(world)
    assert ok(ask(world, f"/takes/{bought['take_id']}", method="GET"))["state"] == "ready"
    return bought["take_id"]


def place(world: Any, take_id: str, placement: str = "insert", **changes: Any) -> dict[str, Any]:
    body = {"take_id": take_id, "placement": placement, "locale": "en", "words": WORDS, **changes}
    return ok(ask(world, "", body))["intro"]


def intro(world: Any) -> dict[str, Any] | None:
    return ok(ask(world, method="GET"))["intro"]


def parts(world: Any) -> dict[str, dict[str, Any]]:
    [group] = listing(world)["groups"]
    return {child["child_id"]: child for child in group["children"]}


def listing(world: Any) -> dict[str, Any]:
    return ok(world.http("GET", f"/plan-items/{world.edit.item_id}/effect-groups"))


def patch(world: Any, child: str, **change: Any) -> Any:
    seen = listing(world)
    [group] = seen["groups"]
    return world.http(
        "PATCH",
        f"/plan-items/{world.edit.item_id}/effect-groups/{group['group_id']}/children/{child}",
        json={
            "draft_revision": seen["draft_revision"],
            "base_generation": seen["base_generation"],
            "patch": change,
        },
    )


def timeline(world: Any) -> dict[str, Any]:
    path = f"/plan-items/{world.edit.item_id}/variants/{montage.VARIANT}/timeline"
    return ok(world.http("GET", path))


def slots(world: Any) -> list[dict[str, Any]]:
    known = TimelineSlotEdit.model_fields
    return [
        {key: value for key, value in row.items() if key in known and value is not None}
        for row in timeline(world)["slots"]
    ]


def save(world: Any, **lanes: Any) -> Any:
    """The phone's Save: what its open draft holds, and the clip revision it opened."""
    drafted = phone.sections(world)
    shown = ("timeline_slots", "text_elements", "sound_effects", "visual_blocks", "effect_groups")
    sent = {lane: drafted[lane] for lane in shown if drafted.get(lane) is not None}
    revision = timeline(world)["revision_number"]
    named = {} if revision is None else {"guided_revision_number": revision}
    answer = phone.save(world, **{"editor_state_version": 2, **named, **sent, **lanes})
    assert answer.status_code == 200, answer.text
    return recipe(world)


def recipe(world: Any) -> Any:
    with sync_session() as db:
        return device_status(db.get(Job, world.edit.job_id), montage.VARIANT).request.recipe


def clips(made: Any) -> list[Any]:
    """Every picture of the recipe, in the order it plays."""
    found = [clip for track in made.tracks if track.kind != "audio" for clip in track.clips]
    return sorted(found, key=lambda clip: clip.timeline_start)


def hers(made: Any) -> list[tuple[Any, ...]]:
    """When each of her clips plays, and from which of its seconds."""
    return [
        (c.source_asset_id, round(c.timeline_start, 4), round(c.source_start, 4), c.source_duration)
        for c in clips(made)
        if c.source_asset_id.startswith("clip-")
    ]


def intro_clip(made: Any) -> Any:
    [clip] = [c for c in clips(made) if not c.source_asset_id.startswith("clip-")]
    return clip


def words_shown(made: Any) -> set[str]:
    return {said(layer) for layer in made.text_layers}


def said(layer: Any) -> str:
    # A wrapped title is one run per line, and the wrap drops the space at the break.
    # Join those lines with a space so "Match day" still reads as the words shown.
    parts: list[str] = []
    previous_baseline: float | None = None
    for run in layer.runs:
        if previous_baseline is not None and run.baseline_y != previous_baseline:
            parts.append(" ")
        parts.append(run.text)
        previous_baseline = run.baseline_y
    return "".join(parts)


# ── The slice test ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize("placement", ["insert", "cover"])
def test_5_the_intro_plays_whole_and_her_clips_keep_their_seconds(shaped, shape, placement):
    before = save(shaped)
    pin(shaped) if shape == "portrait" else None
    take = make(shaped, placement)
    shown = place(shaped, take, placement)
    assert shown == {
        **{"group_id": shown["group_id"], "placement": placement, "take_id": take},
        **{"locale": "en", "locales": ["en", "tr"], "ends_on_opening": True},
    }
    made = save(shaped)
    clip = intro_clip(made)
    assert (clip.timeline_start, round(clip.source_start * 30)) == (0, 0)
    assert round(clip.source_duration * 30) == 90
    assert clip.volume == 0
    later = 3.0 if placement == "insert" else 0.0
    assert hers(made) == [
        (asset, round(at + later, 4), source, length) for asset, at, source, length in hers(before)
    ]
    assert made.duration == pytest.approx(before.duration + later)
    # Nothing a build that plays a creator's own added video does not know already.
    added = made.required_capabilities - before.required_capabilities
    assert added <= {
        *{"visualVideos", "visualBlocks", "alphaOverlay", "audioMix"},
        *{"authoredText", "positionedText", "animatedText"},
    }
    assert {"Lisboa", "THE GELATO RUN", illustrated_intro.STARS} <= words_shown(made)


# ── 1, 2, 3, 4: what is bought ──────────────────────────────────────────────────


def test_1_the_price_comes_first_and_one_tap_buys_once(world):
    asked = request()
    offer = ok(ask(world, "/quote", asked))
    assert (offer["estimate_usd"], offer["seconds"], offer["take_id"]) == (0.3, 3, None)
    assert ok(ask(world, "/quote", asked)) == offer
    assert (world.fake.submits, world.operations(), world.ledger()) == ([], [], [])

    assert refused(order(world, asked, {**offer, "approved_digest": "0" * 64})) == (
        "intro_quote_changed"
    )
    other = request(look={**LOOK, "medium": "thick red paint"})
    assert refused(order(world, other, offer)) == "intro_quote_changed"
    assert world.fake.submits == []

    first, second = (ok(order(world, asked, offer))["take_id"] for _ in range(2))
    assert first == second
    world.work()
    [sent] = [submit["payload"] for submit in world.fake.submits]
    assert {key: sent[key] for key in ("duration", "resolution", "aspect_ratio", "audio")} == {
        **{"duration": 3, "resolution": "720p", "aspect_ratio": "9:16", "audio": False}
    }
    assert sent["prompt"] == (
        "Move into the gelato cup. Its melting swirl becomes loose blue ink lines. The lines build "
        "the perspective of a steep Lisbon street. Travel into the illustration and settle into "
        "the supplied real frame. One continuous move. No titles or added lettering."
    )
    assert ok(ask(world, "/quote", asked))["take_id"] == first


def test_1_an_effect_that_is_not_listed_is_not_sold(world, monkeypatch):
    monkeypatch.setattr(settings, "generated_effects_enabled_ids", ["09"])
    assert refused(ask(world, "/quote", request())) == "intro_unavailable"


def frame_of(image: Path) -> float:
    """Which frame of the footage a picture shows, by its brightness."""
    return Image.open(image).convert("L").resize((1, 1)).getpixel((0, 0)) / 0.6 * 219 / 255


def shade(world: Any, path: str, index: int, tmp_path: Path) -> float:
    clip, shot = tmp_path / "copy.mp4", tmp_path / f"{index}.png"
    clip.write_bytes(world.store.objects[path])
    subprocess.run(
        [
            *("ffmpeg", "-v", "error", "-y", "-i", str(clip), "-vf", f"select=eq(n\\,{index})"),
            *("-frames:v", "1", str(shot)),
        ],
        check=True,
    )
    return frame_of(shot)


@pytest.mark.parametrize(("placement", "last"), [("insert", 30), ("cover", 119)])
def test_2_the_take_starts_on_her_frame_and_ends_on_the_opening_shot(
    shaped, shape, placement, last, tmp_path
):
    make(shaped, placement)
    [operation] = shaped.operations()
    assert round(operation.duration_s * 30) == 90
    [asset] = [v for v in shaped.visuals() if v.id == operation.asset_id]
    # Her clip starts at 1 s of its footage. The frame she chose is the one at 2 s of clip 1.
    # The exact second is told by the record. The brightness below only says which shot it is.
    place(shaped, str(operation.id), placement)
    [group] = phone.sections(shaped)[effect_groups.KEY]
    seconds = {source["role"]: source["start_s"] for source in group["sources"]}
    assert (seconds["start_frame"], round(seconds["end_frame"] * 30, 3)) == (2.0, last)
    [sent] = [submit["payload"] for submit in shaped.fake.submits]
    start, end = (shaped.fake._uploaded(sent[f"{edge}_image_url"]) for edge in ("start", "end"))
    # Cutting a flat picture moves its brightness by up to two levels, which is under five frames.
    assert frame_of(start) == pytest.approx(60, abs=5)
    assert frame_of(end) == pytest.approx(last, abs=5)
    # Two more encodes make the stored copy a little darker, so it only tells the two apart.
    assert shade(shaped, asset.gcs_path, 0, tmp_path) == pytest.approx(60, abs=12)
    assert shade(shaped, asset.gcs_path, 89, tmp_path) == pytest.approx(last, abs=12)


def test_3_a_take_of_another_length_is_neither_offered_nor_placed(world):
    asked = request()
    take = make(world)
    with sync_session() as db:
        operation = db.get(type(world.operations()[0]), uuid.UUID(take))
        note = copy.deepcopy(operation.request_metadata)
        note["effect_group"]["frames"] = 62
        operation.request_metadata = note
        db.commit()
    assert ok(ask(world, "/quote", asked))["take_id"] is None
    body = {"take_id": take, "placement": "insert", "locale": "en", "words": WORDS}
    assert refused(ask(world, "", body)) == "take_unavailable"


def test_4_an_opening_that_changed_is_told_and_never_bought_unseen(world):
    asked = request()
    offer = ok(ask(world, "/quote", asked))
    rows = slots(world)
    rows[0]["in_s"] += 1.0
    phone.write(world, timeline_slots=rows)
    assert refused(order(world, asked, offer)) == "intro_quote_changed"
    assert world.fake.submits == []

    place(world, make(world))
    assert intro(world)["ends_on_opening"] is True
    drafted = phone.sections(world)["timeline_slots"]
    drafted[1]["in_s"] += 1.0
    phone.write(world, timeline_slots=drafted)
    assert intro(world)["ends_on_opening"] is False


def test_4_moving_it_over_the_clip_says_the_take_ends_elsewhere(world):
    take = make(world)
    placed = place(world, take)
    moved = place(world, take, "cover")
    assert (moved["group_id"], moved["placement"]) == (placed["group_id"], "cover")
    assert moved["ends_on_opening"] is False
    made = save(world)
    assert made.duration == pytest.approx(12.0)
    assert place(world, take)["ends_on_opening"] is True
    assert save(world).duration == pytest.approx(15.0)
    assert len(world.fake.submits) == 1


# ── 6, 7: the rest of the video ─────────────────────────────────────────────────


@pytest.mark.parametrize(("first", "code"), [(2.0, "intro_clip_too_short"), (3.5, None)])
def test_6_it_never_covers_the_second_clip(world, first, code):
    pin(world, (first, 4.0, 4.0))
    answer = ask(world, "/quote", request("cover"))
    assert (refused(answer) if code else ok(answer) and None) == code
    ok(ask(world, "/quote", request("insert")))


def test_7_the_ordinary_title_is_not_the_intros(world):
    phone.write(world, text_elements=[ORDINARY])

    def ordinary() -> dict[str, Any]:
        rows = phone.sections(world)["text_elements"]
        return next(row for row in rows if row["id"] == ORDINARY["id"])

    before = ordinary()
    place(world, make(world))
    assert ordinary() == before
    ok(ask(world, "/locale", {"locale": "tr"}))
    ok(patch(world, "title", visible=False))
    assert ordinary() == before
    assert "Match day" in words_shown(save(world))
    ok(ask(world, method="DELETE"))
    assert ordinary() == before
    assert [row["id"] for row in phone.sections(world)["text_elements"]] == [ORDINARY["id"]]


# ── 8, 9: two languages, one file ───────────────────────────────────────────────


def paid(world: Any) -> tuple[int, int, int]:
    return len(world.fake.submits), len(world.operations()), len(world.ledger())


def test_8_both_languages_show_the_same_bytes_and_cost_nothing_more(world):
    take = make(world)
    place(world, take)
    english = save(world)
    bought = paid(world)
    assert bought[:2] == (1, 1)

    assert ok(ask(world, "/locale", {"locale": "tr"}))["intro"]["locale"] == "tr"
    turkish = save(world)
    assert {"Lizbon", "DONDURMA PEŞİNDE"} <= words_shown(turkish)
    assert not {"Lisboa", "THE GELATO RUN"} & words_shown(turkish)

    def file(made: Any) -> Any:
        used = intro_clip(made).source_asset_id
        return next(asset for asset in made.assets if asset.id == used)

    assert file(english) == file(turkish)
    # Asking for the Turkish one from nothing finds the clip that is there.
    ok(ask(world, method="DELETE"))
    assert ok(ask(world, "/quote", request()))["take_id"] == take
    place(world, take, locale="tr")
    assert file(save(world)) == file(english)
    assert paid(world) == bought
    [operation] = world.operations()
    [asset] = [v for v in world.visuals() if v.id == operation.asset_id]
    assert hashlib.sha256(world.store.objects[asset.gcs_path]).hexdigest() == (
        operation.content_sha256
    )


def test_9_a_switch_keeps_stars_fonts_places_and_changed_words(world):
    place(world, make(world))
    ok(patch(world, "title", color="#1E40AF", x_frac=0.3, font_family="Inter-Bold", size_px=170))
    ok(patch(world, "title", text="Lisboa!"))
    ok(patch(world, "stars", color="#FF0000", y_frac=0.2))

    def look(name: str) -> dict[str, Any]:
        fields = parts(world)[name]["fields"]
        keys = ("color", "font_family", "x_frac", "y_frac", "start_s", "end_s")
        return {key: fields[key]["value"] for key in keys}

    before = {name: look(name) for name in ("title", "subtitle", "stars")}
    ok(ask(world, "/locale", {"locale": "tr"}))
    assert {name: look(name) for name in before} == before
    assert parts(world)["title"]["fields"]["text"]["value"] == "Lizbon"
    assert parts(world)["stars"]["fields"]["text"]["value"] == illustrated_intro.STARS
    ok(ask(world, "/locale", {"locale": "en"}))
    title = parts(world)["title"]["fields"]
    assert (title["text"]["value"], title["size_px"]["value"]) == ("Lisboa!", 170)
    assert {name: look(name) for name in before} == before
    assert refused(ask(world, "/locale", {"locale": "de"})) == "intro_words_missing"


# ── 10, 11: Save, reopen, Undo, the title off ───────────────────────────────────


@pytest.mark.parametrize("placement", ["insert", "cover"])
@pytest.mark.parametrize("locale", ["en", "tr"])
def test_10_save_reopen_and_undo_keep_every_part(world, placement, locale):
    empty = save(world)
    sound = phone.catalog_sound(world)["sound_effect_id"]
    take = make(world, placement)
    place(world, take, placement, locale=locale, sound_effect_id=sound)
    ok(patch(world, "subtitle", color="#00FF00"))
    drafted = parts(world)
    made = save(world)
    assert {WORDS[locale]["title"], WORDS[locale]["subtitle"]} <= words_shown(made)
    assert parts(world) == drafted
    [stored] = phone.variant(world)[effect_groups.KEY]
    assert stored["active_take_id"] == take
    assert save(world).model_dump(mode="json") == made.model_dump(mode="json")

    ok(patch(world, "subtitle", color="#0000FF"))
    assert phone.undo(world).status_code == 200
    assert parts(world) == drafted
    ok(ask(world, method="DELETE"))
    assert intro(world) is None
    assert phone.undo(world).status_code == 200
    assert parts(world) == drafted
    assert save(world).model_dump(mode="json") == made.model_dump(mode="json")

    ok(ask(world, method="DELETE"))
    bare = save(world)
    assert (hers(bare), bare.duration) == (hers(empty), empty.duration)
    assert not phone.variant(world).get(effect_groups.KEY)


@pytest.mark.parametrize("locale", ["en", "tr"])
def test_11_without_its_title_the_picture_and_the_rest_play_on(world, locale):
    place(world, make(world), locale=locale)
    whole = save(world)
    words = WORDS[locale]
    layers = [layer for layer in whole.text_layers if said(layer) in {*words.values(), "★ ★ ★"}]
    assert len(layers) == 3
    # Transparent: no box behind the letters, and no lettering in what was bought.
    assert not any(layer.background for layer in layers)
    assert not any(word in str(world.fake.submits[0]) for word in words.values())

    ok(patch(world, "title", visible=False))
    without = save(world)
    assert words_shown(without) == words_shown(whole) - {words["title"]}
    assert intro_clip(without) == intro_clip(whole)
    assert parts(world)["title"]["hidden"] is True
    ok(patch(world, "title", visible=True))
    assert words_shown(save(world)) == words_shown(whole)


# ── 12, 13: framing and grade ───────────────────────────────────────────────────


@pytest.mark.parametrize("placement", ["insert", "cover"])
def test_12_a_framing_is_drawn_on_the_intro_alone(shaped, shape, placement):
    place(shaped, make(shaped, placement), placement)
    plain = save(shaped)
    assert intro_clip(plain).source_crop is None
    ok(patch(shaped, "picture", framing={shape: {"zoom": 2.0, "center_x": 0.9, "center_y": 0.5}}))
    drawn = save(shaped)
    crop = intro_clip(drawn).source_crop
    # Twice as close, and moved back inside: 0.9 would show an edge.
    assert (crop.x, crop.y, crop.width, crop.height) == (0.5, 0.25, 0.5, 0.5)
    assert "sourceCrop" in drawn.required_capabilities
    assert hers(drawn) == hers(plain)
    assert not any(c.source_crop for c in clips(drawn) if c.source_asset_id.startswith("clip-"))

    other = "landscape" if shape == "portrait" else "portrait"
    ok(patch(shaped, "picture", framing={other: {"zoom": 3.0, "center_x": 0.1, "center_y": 0.1}}))
    assert intro_clip(save(shaped)).source_crop == crop
    ok(patch(shaped, "picture", framing={shape: None}))
    assert intro_clip(save(shaped)).source_crop is None


def test_12_the_framing_stays_when_the_intro_moves(world):
    take = make(world)
    place(world, take)
    ok(
        patch(
            world, "picture", framing={"portrait": {"zoom": 2.0, "center_x": 0.5, "center_y": 0.5}}
        )
    )
    crop = intro_clip(save(world)).source_crop
    for placement in ("cover", "insert"):
        place(world, take, placement)
        assert intro_clip(save(world)).source_crop == crop


def test_12_a_framing_is_measured_on_the_providers_own_file():
    def crop(width: int, height: int, **framing: float) -> dict[str, float]:
        picture = {"role": "picture", "framing": {"portrait": framing}}
        take = {"id": "t", "original": {"width": width, "height": height}}
        return effect_group_edits.picture_crop(
            {"children": [picture], "takes": [take], "active_take_id": "t"}
        )

    # A file a tenth wider than the video: our copy lost its sides, so a center lies further out.
    assert crop(792, 1280, zoom=4, center_x=0.6, center_y=0.5)["x"] == pytest.approx(0.485)
    assert crop(720, 1280, zoom=4, center_x=0.6, center_y=0.5)["x"] == pytest.approx(0.475)
    assert crop(720, 1280, zoom=1, center_x=0.6, center_y=0.5) is None


def test_13_a_color_no_renderer_draws_is_not_offered(world):
    place(world, make(world))
    before = phone.read(world)["draft_revision"]
    for key in effect_group_edits.GRADE:
        field = parts(world)["grade"]["fields"][key]
        assert (field["edit"], field["reason"]) == ("unavailable", "not_drawn")
        assert refused(patch(world, "grade", **{key: 0.4})) == "effect_group_not_drawn"
    assert phone.read(world)["draft_revision"] == before


@pytest.fixture
def colors(world, monkeypatch):  # noqa: ANN001, ANN201
    """`clipGrade` is verified, and the app sends its protocol number as the real one does."""
    world.protocol = max(world.protocol, CLIP_GRADE_PROTOCOL)
    return draws_grades(world, monkeypatch)


@pytest.mark.parametrize("placement", ["insert", "cover"])
def test_13_a_color_changes_the_intro_and_nothing_else(colors, placement):
    world = colors
    place(world, make(world, placement), placement)
    plain, before, bought = save(world), parts(world), paid(world)
    ok(patch(world, "grade", warmth=0.4, saturation=-0.2))
    after = parts(world)
    assert after["grade"]["fields"]["warmth"] == {"edit": "local", "value": 0.4, "reason": None}
    assert {k: v for k, v in after.items() if k != "grade"} == {
        k: v for k, v in before.items() if k != "grade"
    }
    warm = save(world)
    assert intro_clip(warm).grade.model_dump() == {
        **{"brightness": 0.0, "contrast": 0.0, "saturation": -0.2, "warmth": 0.4}
    }
    assert hers(warm) == hers(plain)
    assert (warm.text_layers, warm.audio, warm.duration) == (
        *(plain.text_layers, plain.audio),
        plain.duration,
    )
    assert paid(world) == bought

    # The words change over it, in the other language too, and the color stays.
    ok(ask(world, "/locale", {"locale": "tr"}))
    ok(patch(world, "title", text="Lizbon!"))
    assert intro_clip(save(world)).grade == intro_clip(warm).grade
    assert paid(world) == bought


def test_13_an_app_that_cannot_draw_a_color_is_not_offered_one(colors):
    place(colors, make(colors))
    colors.protocol = CLIP_GRADE_PROTOCOL - 1
    assert parts(colors)["grade"]["fields"]["warmth"]["reason"] == "not_drawn"
    assert refused(patch(colors, "grade", warmth=0.4)) == "effect_group_not_drawn"


# ── 14 to 17: who and when ──────────────────────────────────────────────────────


def test_14_the_app_is_told_when_it_may_offer_an_intro(world, monkeypatch):
    def told() -> bool:
        return ok(ask(world, method="GET"))["can_make"]

    assert told() is True
    with monkeypatch.context() as off:
        off.setattr(settings, "scene_clips_min_client_protocol", world.protocol + 1)
        assert told() is False
    with monkeypatch.context() as off:
        off.setattr(settings, "scene_clips_user_ids", [str(uuid.uuid4())])
        assert told() is False
    with monkeypatch.context() as off:
        off.setattr(settings, "generated_effects_enabled_ids", ["01"])
        assert told() is False
    place(world, make(world))
    assert told() is True
    assert ok(ask(world, method="DELETE")) == {"intro": None, "can_make": True}


@pytest.mark.parametrize("features", [phone.OLD_BUILD, phone.NEW_BUILD])
def test_14_an_app_that_cannot_show_it_keeps_its_video(world, features):
    take = make(world)
    before = save(world)
    draft = phone.read(world)["draft_revision"]
    world.features = features
    body = {"take_id": take, "placement": "insert", "locale": "en", "words": WORDS}
    for placement in ("insert", "cover"):
        assert refused(ask(world, "", {**body, "placement": placement})) == "unsupported_client"
        assert refused(ask(world, "/quote", request(placement))) == "unsupported_client"
    assert phone.read(world)["draft_revision"] == draft
    assert save(world).model_dump(mode="json") == before.model_dump(mode="json")
    assert len(world.fake.submits) == 1


@pytest.mark.parametrize("placement", ["insert", "cover"])
def test_14_an_older_app_opens_and_saves_an_edit_that_has_an_intro(world, placement):
    place(world, make(world), placement)
    made = save(world)
    groups = phone.variant(world)[effect_groups.KEY]
    world.features, protocol = phone.OLD_BUILD, world.protocol
    world.protocol = settings.scene_clips_min_client_protocol - 1
    try:
        again = save(world, effect_groups=None)
    finally:
        world.features, world.protocol = SHOWS_IT, protocol
    assert again.model_dump(mode="json") == made.model_dump(mode="json")
    assert phone.variant(world)[effect_groups.KEY] == groups
    assert intro(world)["placement"] == placement


def test_15_a_lane_that_cannot_move_refuses_the_insert_only(world):
    take = make(world)
    with sync_session() as db:
        job = db.get(Job, world.edit.job_id, with_for_update=True)
        plan = copy.deepcopy(job.assembly_plan)
        plan["variants"][0]["color_moments"] = {"end_fade": True}
        job.assembly_plan = plan
        db.commit()
    body = {"take_id": take, "placement": "insert", "locale": "en", "words": WORDS}
    assert refused(ask(world, "", body)) == "intro_lanes_blocked"
    assert place(world, take, "cover")["placement"] == "cover"


def test_16_off_means_nothing_is_written(world, monkeypatch):
    save(world)
    before = phone.fingerprint(phone.variant(world))
    monkeypatch.setattr(settings, "effect_groups_enabled", False)
    assert refused(ask(world, "/quote", request())) == "effect_groups_disabled"
    assert refused(ask(world, method="DELETE")) == "effect_groups_disabled"
    assert phone.fingerprint(phone.variant(world)) == before
    assert effect_groups.KEY not in phone.variant(world)
    assert world.operations() == []


@pytest.mark.parametrize("placement", ["insert", "cover"])
@pytest.mark.parametrize("switch", ["phone_editor_media_enabled", "visual_blocks_enabled"])
def test_16_what_a_save_would_refuse_is_neither_sold_nor_placed(
    world, monkeypatch, switch, placement
):
    take = make(world)
    draft = phone.read(world)["draft_revision"]
    monkeypatch.setattr(settings, switch, False)
    body = {"take_id": take, "placement": placement, "locale": "en", "words": WORDS}
    assert refused(ask(world, "/quote", request(placement))) == "not_editable"
    assert refused(ask(world, "", body)) == "not_editable"
    monkeypatch.setattr(settings, switch, True)
    assert phone.read(world)["draft_revision"] == draft


def test_16_a_sound_waits_for_its_switch(world, monkeypatch):
    take = make(world)
    monkeypatch.setattr(settings, "sound_effects_enabled", False)
    body = {"take_id": take, "placement": "cover", "locale": "en", "words": WORDS}
    assert refused(ask(world, "", {**body, "sound_effect_id": "any"})) == "intro_sound_missing"


def test_17_only_her_own_clips_and_takes(world):
    foreign = request(start={**START, "media_id": "clip-9"})
    assert refused(ask(world, "/quote", foreign)) == "intro_frame_unusable"
    beyond = request(start={**START, "source_s": 11.0})
    assert refused(ask(world, "/quote", beyond)) == "intro_frame_unusable"
    body = {"take_id": str(uuid.uuid4()), "placement": "insert", "locale": "en", "words": WORDS}
    assert refused(ask(world, "", body)) == "take_unavailable"
