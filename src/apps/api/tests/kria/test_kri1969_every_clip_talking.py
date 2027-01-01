"""KRI-1969: "this one clip" read as something a Talking video can't do.

Prod row r1, "Make a talk to camera video with this one clip.", is filed as `select`, global,
`{"all": true}`. The draft listed it under "Have a look at these"; the finished video, made from
exactly that clip, said "Couldn't ... (A Talking video can't do this, so it stays as filmed)".
KRI-1405 answers "use all my clips" from the draft's clip count, which a finished render has not.

The row and the reported sentences are the ticket's; the media ids, the job and the variant are
made up in the shape production stores. The finished half runs the real review
(`_approved_generation_requirements_review`), the draft half the real readiness check.

Failure modes written before the fix (each has a test below):
 1. one clip, finished video: "Couldn't", in EN, TR or DE;
 2. one clip: the draft and the finished video give different answers;
 3. several clips, one not in the render: "Done", or "Couldn't" with no word on what is missing;
 4. several clips, one sent to the phone but never placed: "Done" by counting the files sent;
 5. several clips that all play: not "Done";
 6. several clips with no record of what played, or no record of what was attached: any claim;
 7. one video and photos: "all" is claimed from the video alone;
 8. a row that picks something ("the second clip") is read as "all of them";
 9. the switch off changes today's answers.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest

from app.config import settings
from app.kria.approval_readiness import APPROVABLE, assess_readiness
from app.kria.brief import BriefRequirement, CreativeBrief
from app.kria.brief_binding import BriefBinding
from app.kria.reply_language import reply_language_for
from app.services import creator_capabilities as capabilities
from app.tasks import kria_runtime
from tests._prod_profile import PROD_VERIFIED_FEATURES, apply_prod_profile

THREAD = uuid.UUID("5e0c7d5a-6c0f-4a53-9b6e-1f8f2f0d1969")
CREATOR = uuid.UUID("7b56dd6f-6b9a-4634-89c8-ce91bb50a50d")
TURN = "cc9df523-d762-4997-a191-60237646acb0"
CLIPS = [f"analysis-proxy-ios-1969000{n}-DDF4-4334-8AE5-2CB94F898726.mp4" for n in range(1, 4)]
PHOTO = "asset-0a6e2c68-d764-4fe3-b2d9-c67e03f53b75"
CANT = "A Talking video can't do this, so it stays as filmed"
ONE_VIDEO = {
    "en": "This video is made from the one video you attached",
    "tr": "Bu video eklediğin tek videodan yapılıyor",
    "de": "Dieses Video entsteht aus dem einen Video, das du angehängt hast",
}


def _all_clips(description="Make a talk to camera video with this one clip.", **facts):
    return BriefRequirement(
        id="r1",
        kind="select",
        scope="global",
        description=description,
        facts=facts or {"all": True},
        status="open",
        source_turn_id=TURN,
    )


def _prod(monkeypatch, *, german=False):
    apply_prod_profile(monkeypatch)
    monkeypatch.setattr(settings, "talking_multi_clip_enabled", True)
    monkeypatch.setattr(settings, "phone_render_user_ids", [])
    monkeypatch.setattr(settings, "phone_subtitled_rendering_enabled", True)
    monkeypatch.setattr(settings, "phone_render_verified_features", list(PROD_VERIFIED_FEATURES))
    if german:
        monkeypatch.setattr(settings, "kria_german_replies_enabled", True)


def _multi(speakers, cutaways=(), unplaced=()):
    return {
        "phone_talking_multi_clip": {
            "version": 1,
            "speaker_media_ids": list(speakers),
            "cutaways": [
                {"media_id": m, "start_s": 4.0 * i + 2, "end_s": 4.0 * i + 4}
                for i, m in enumerate(cutaways)
            ],
            "unplaced": [
                {"media_id": m, "position": CLIPS.index(m) + 1, "reason": "no_room"}
                for m in unplaced
            ],
        }
    }


def _finished(req, attached, *, sent=None, played=None, photos=(), language="en", snapshot=True):
    """The finished video's review: (text, the row's receipt)."""
    media = {"clip_assignments": [{"media_id": m, "kind": "video"} for m in attached]}
    if photos:
        media["visuals"] = [{"media_id": m, "kind": "image"} for m in photos]
    brief = CreativeBrief(version=1, requirements=[req])
    binding = BriefBinding.create(THREAD, brief, media_snapshot=media if snapshot else None)
    raw = binding.model_dump(mode="json")
    variant = {
        "variant_id": "subtitled",
        "resolved_archetype": "subtitled",
        "duration_s": 24.8,
        "render_generation_id": "29d59ee4-271a-4571-8167-00414f7b385b",
        **(played or {}),
    }
    job = SimpleNamespace(
        id=uuid.UUID("26556f5a-cf2a-4ec2-8e4c-321fc84f1969"),
        assembly_plan={
            "variants": [variant],
            "_phone_sources_v1": [
                {"media_id": m, "original": {"kind": "video"}}
                for m in (attached if sent is None else sent)
            ],
            "creator_brief_binding": raw,
        },
        all_candidates={},
    )
    execution = SimpleNamespace(result={"brief_binding": raw}, target_draft_id=None)
    with reply_language_for(language):
        text, receipts = kria_runtime._approved_generation_requirements_review(
            None, SimpleNamespace(id=THREAD), job, variant, execution, "Your video is ready."
        )
    (receipt,) = receipts
    return text, receipt


def _draft(req, attached, *, photos=(), language="en"):
    """The draft's own answer for the row, before approval."""
    media = [{"media_id": m, "kind": "video", "duration_s": 24.8} for m in attached]
    media += [{"media_id": m, "kind": "image", "label": "photo.jpg"} for m in photos]
    manifest = capabilities.resolve_creator_manifest(
        item_id="f0fcb94e-7556-44db-8b0f-d7dff0c0588e",
        edit_format="subtitled",
        media=media,
        phone_source_media_ids=list(attached),
        phone_rendering_allowed=True,
    )
    strategy = {
        "pacing": "balanced",
        "direction": "native",
        "rationale": "The take, with captions.",
        "intro_hook": "Begin on the first words.",
        "edit_format": "subtitled",
        "caption_style": "clean",
        "audio_strategy": "original_audio",
        "render_program": "native",
        "story_structure": [],
        "selected_media_ids": list(attached),
        "video_reuse_policy": "once",
        "optional_treatments": [],
    }
    with reply_language_for(language):
        report = assess_readiness(
            CreativeBrief(version=1, requirements=[req]),
            strategy,
            media={"clip_paths": list(attached)},
            manifest=manifest,
            creator_id=CREATOR,
            protected_regions=[],
            protected_marks=True,
        )
    return next(row for row in report["requirements"] if row["requirement_id"] == "r1")


@pytest.mark.parametrize("language", ["en", "tr", "de"])
@pytest.mark.parametrize("facts", [{"all": True}, {"scope": "all"}])
def test_one_clip_is_done_on_the_draft_and_on_the_finished_video(monkeypatch, language, facts):
    _prod(monkeypatch, german=True)
    req = _all_clips(**facts)
    row = _draft(req, CLIPS[:1], language=language)
    text, receipt = _finished(req, CLIPS[:1], language=language)
    assert (row["disposition"], row["reason"]) == ("executable", ONE_VIDEO[language])
    assert (receipt["status"], receipt["verification"]) == ("met", "checked"), text
    assert receipt["reason"] == ONE_VIDEO[language]
    if language == "en":
        assert "Done: Make a talk to camera video with this one clip." in text
        assert "Couldn't" not in text and "Have a look" not in text


@pytest.mark.parametrize(
    ("sent", "played"),
    [
        # Never sent to the phone, so it cannot be in the video.
        (CLIPS[:2], _multi(CLIPS[:1], CLIPS[1:2])),
        # Sent, but the writer found no room for it.
        (CLIPS, _multi(CLIPS[:1], CLIPS[1:2], CLIPS[2:])),
        # Sent, and only the unplaced list tells.
        (CLIPS, _multi(CLIPS[:2], (), CLIPS[2:])),
    ],
)
@pytest.mark.parametrize(
    ("language", "reason"),
    [("en", "Left out 1 of your 3 clips"), ("tr", "3 klibinden 1 tanesi dışarıda kaldı")],
)
def test_a_missing_clip_is_said(monkeypatch, sent, played, language, reason):
    _prod(monkeypatch)
    _text, receipt = _finished(
        _all_clips("Use all my clips."), CLIPS, sent=sent, played=played, language=language
    )
    assert (receipt["status"], receipt["reason"]) == ("partial", reason)


def test_every_clip_that_plays_is_done(monkeypatch):
    _prod(monkeypatch)
    text, receipt = _finished(
        _all_clips("Use all my clips."), CLIPS, played=_multi(CLIPS[:2], CLIPS[2:])
    )
    assert (receipt["status"], receipt["verification"]) == ("met", "checked"), text


@pytest.mark.parametrize(
    "case",
    [
        {},  # no record of which clips play
        {"played": _multi(CLIPS[:2])},  # the third is neither placed nor listed as left out
        {"played": _multi(CLIPS[:2], CLIPS[2:]), "snapshot": False},
    ],
)
def test_several_clips_without_proof_claim_nothing(monkeypatch, case):
    _prod(monkeypatch)
    text, receipt = _finished(_all_clips("Use all my clips."), CLIPS, **case)
    assert receipt["verification"] == "unchecked", text
    assert CANT not in text and "Done:" not in text


def test_one_video_and_photos_never_claims_all_of_it(monkeypatch):
    _prod(monkeypatch)
    req = _all_clips("Use everything I attached.")
    text, receipt = _finished(req, CLIPS[:1], photos=[PHOTO])
    row = _draft(req, CLIPS[:1], photos=[PHOTO])
    assert receipt["verification"] == "unchecked" and CANT not in text and "Done:" not in text
    assert row["reason"] != ONE_VIDEO["en"]


def test_a_real_pick_is_not_read_as_all_of_them(monkeypatch):
    _prod(monkeypatch)
    req = _all_clips("Use only the second clip.", position=2)
    _text, receipt = _finished(req, CLIPS[:2], played=_multi(CLIPS[:2]))
    assert receipt["status"] != "met"


def test_the_switch_off_keeps_the_reported_answers(monkeypatch):
    _prod(monkeypatch)
    monkeypatch.setattr(settings, "single_take_pointer_ask_enabled", False)
    text, receipt = _finished(_all_clips(), CLIPS[:1])
    assert (receipt["status"], receipt["reason"]) == ("not_possible", CANT), text
    row = _draft(_all_clips(), CLIPS[:1])
    assert row["disposition"] in APPROVABLE and row["reason"] != ONE_VIDEO["en"]
