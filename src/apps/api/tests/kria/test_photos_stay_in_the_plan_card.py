"""The plan card and the length budget count the photos the worker will place.

The card's Visuals (`creator_render_contract._edit_visuals`) and the budget's held stills
(`planner._held_visual_pool`) used to re-read the Main Creator's own `selected` list, so a model
pick naming only videos took every photo out of the card and off the budget while the worker (and
the creator's attachments) still held them. Failure modes written first:

* a model pick naming only videos empties the card's photos and the budget's stills;
* a model pick naming one photo drops the other from both;
* "videos only" (the creator's own typed ask) must still empty both (negative control);
* one photo the creator tapped out leaves exactly that one out of both (negative control);
* a photo list with no bound brief (legacy) drops nothing.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.kria.brief import BriefRequirement, CreativeBrief
from app.kria.planner import _held_visual_pool
from app.services.creator_render_contract import _edit_visuals

PHOTOS = ("asset-a", "asset-b")
VIDEO_PICK = {
    "edit_format": "montage",
    "media_scope": "selected",
    "selected_media_ids": ["clip-0", "clip-1"],
}


def _snapshot() -> dict:
    return {"visuals": [{"media_id": photo, "kind": "image"} for photo in PHOTOS]}


def _manifest() -> SimpleNamespace:
    return SimpleNamespace(
        media=[SimpleNamespace(media_id=photo, kind="image") for photo in PHOTOS]
    )


def _videos_only() -> CreativeBrief:
    return CreativeBrief(
        version=1,
        requirements=[
            BriefRequirement(
                id="clips-only",
                kind="select",
                scope="global",
                description="video clips only",
                facts={"only_media_kind": "video"},
            )
        ],
    )


def _worded_skip() -> CreativeBrief:
    """A `select` ask the extractor left in plain words (no typed fact)."""
    return CreativeBrief(
        version=1,
        requirements=[
            BriefRequirement(
                id="skip-photo",
                kind="select",
                scope="global",
                description="skip the photo of the empty seat",
                facts={},
            )
        ],
    )


def _tapped_out(photo: str) -> dict:
    return {
        "op": "exclude",
        "attribute": "that photo",
        "status": "resolved",
        "assignments": [{"media_id": photo, "evidence": "creator selected", "confidence": 1.0}],
    }


def _card(strategy: dict, brief: CreativeBrief | None = None) -> list[str]:
    return [row["media_id"] for row in _edit_visuals(_snapshot(), strategy, brief=brief)]


def _budget(strategy: dict, brief: CreativeBrief | None = None) -> list[str]:
    return list(_held_visual_pool(_manifest(), strategy, brief) or ())


@pytest.mark.parametrize("read", [_card, _budget], ids=["plan-card", "length-budget"])
class TestEveryReaderAgrees:
    def test_a_model_pick_naming_only_videos_keeps_every_photo(self, read) -> None:
        assert read(VIDEO_PICK) == list(PHOTOS)

    def test_a_model_pick_naming_one_photo_keeps_the_other(self, read) -> None:
        pick = {**VIDEO_PICK, "selected_media_ids": [*VIDEO_PICK["selected_media_ids"], PHOTOS[0]]}
        assert read(pick) == list(PHOTOS)

    def test_the_creators_videos_only_ask_leaves_none(self, read) -> None:
        assert read(VIDEO_PICK, _videos_only()) == []

    def test_a_photo_the_creator_tapped_out_is_the_only_one_left_out(self, read) -> None:
        strategy = {**VIDEO_PICK, "resolved_clip_intents": [_tapped_out(PHOTOS[1])]}
        assert read(strategy) == [PHOTOS[0]]

    def test_a_worded_select_ask_lets_the_pick_name_the_photos(self, read) -> None:
        """Replay `leverkusen_m1_run2_simpler_order`: the creator's photo subset is only worded."""
        pick = {**VIDEO_PICK, "selected_media_ids": [*VIDEO_PICK["selected_media_ids"], PHOTOS[0]]}
        assert read(pick, _worded_skip()) == [PHOTOS[0]]

    def test_a_typed_include_ask_names_no_photo_subset(self, read) -> None:
        include = CreativeBrief(
            version=1,
            requirements=[
                BriefRequirement(
                    id="use-photo",
                    kind="select",
                    scope="global",
                    description="use my steak photo too",
                    facts={"include_media_kind": "photo"},
                )
            ],
        )
        assert read(VIDEO_PICK, include) == list(PHOTOS)
