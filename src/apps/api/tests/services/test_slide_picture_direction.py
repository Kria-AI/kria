import json

import pytest

from app.agents._runtime import ModelClient
from app.agents.edit_copilot import EditCopilotAgent, EditCopilotInput
from app.services.slide_post_chat_edit import build_slide_post_snapshot, finish_prepared_chat
from tests.services.test_slide_post_chat_edit import _asset, _by_id, _draft

REQUEST = "Make coordinated watercolor pictures for slide 2 and slide 3."


@pytest.mark.parametrize(
    "message,allowed",
    [
        ("Suggest stickers that fit these photos.", True),
        ("Generate stickers based on what fits.", True),
        ("Bu fotoğraflara uygun çıkartmalar öner.", True),
        ("Schlage passende Sticker für diese Fotos vor.", True),
        ("Do not generate stickers.", False),
        ("Suggest stickers for slide 1.", False),
        ("Move the sticker to the left.", False),
        ("Make the sticker smaller.", False),
    ],
)
def test_sticker_ideas_are_bound_to_reviewable_photos(message, allowed):
    from app.schemas.slide_picture_direction import parse_picture_direction

    assets = [_asset(), _asset()]
    draft = _draft(assets)
    snapshot = build_slide_post_snapshot(draft, _by_id(assets), picture_direction_enabled=True)
    raw = {
        "request_quote": message,
        "style": "Navy and yellow screenprint",
        "slides": [{"slide_id": "s1", "subject": "A flying canary", "corner": "top_right"}],
    }
    direction = parse_picture_direction(raw, message, snapshot)
    assert bool(direction) is allowed
    if allowed:
        assert direction.slides[0].corner == "top_right"
        snapshot["slots"][1]["has_stickers"] = True
        assert parse_picture_direction(raw, message, snapshot) is None
        raw["slides"][0]["slide_id"] = "unknown"
        assert parse_picture_direction(raw, message, snapshot) is None


def parse(snapshot, *, request=REQUEST, style="Limited cobalt palette", ops=None):
    agent = EditCopilotAgent(ModelClient())
    document = EditCopilotInput(utterance=request, variant_snapshot=snapshot)
    raw = {
        "intent": "edit" if ops else "describe",
        "reply": "I staged the title." if ops else "I generated three pictures.",
        "confidence": 0.95,
        "ops": ops or [],
        "picture_direction": {
            "request_quote": REQUEST,
            "style": style,
            "slides": [
                {"slide_id": "s1", "subject": "An open-air stage"},
                {"slide_id": "s2", "subject": "A small crowd"},
            ],
        },
    }
    return agent.parse(json.dumps(raw), document)


def test_picture_direction_is_a_review_only_proposal_bound_to_existing_assets():
    assets = [_asset(), _asset(), _asset()]
    draft = _draft(assets)
    snap = build_slide_post_snapshot(draft, _by_id(assets), picture_direction_enabled=True)
    result = finish_prepared_chat(draft, None, draft.version, parse(snap))
    assert result.draft is None
    assert result.outcome == "no_effect"
    assert "No images were generated" in result.reply
    direction = result.model_dump(mode="json")["picture_direction"]
    assert direction["style"] == "Limited cobalt palette"
    assert direction["slides"] == [
        {"slide_id": "s1", "source_asset_id": str(assets[1].id), "subject": "An open-air stage"},
        {"slide_id": "s2", "source_asset_id": str(assets[2].id), "subject": "A small crowd"},
    ]
    assert all(slide.edits is None for slide in draft.slides)


def test_picture_and_independent_title_share_the_existing_typed_receipt():
    assets = [_asset(), _asset(), _asset()]
    draft = _draft(assets)
    snap = build_slide_post_snapshot(draft, _by_id(assets), picture_direction_enabled=True)
    output = parse(
        snap,
        request='Give slide 1 the opening title "Cobalt stage". ' + REQUEST,
        ops=[
            {"op": "add_text", "text": "Cobalt stage", "start_s": 0, "end_s": 1, "slide_id": "s0"}
        ],
    )
    result = finish_prepared_chat(draft, None, draft.version, output)
    assert result.outcome == "edited"
    assert result.draft.slides[0].edits.effective_texts()[0].text == "Cobalt stage"
    assert result.picture_direction is not None
    assert "No images were generated." in result.reply
    # The worker's JSON receipt must round-trip through the same response schema.
    assert type(result).model_validate(result.model_dump(mode="json")) == result
    assert [slide.asset_id for slide in result.draft.slides] == [asset.id for asset in assets]


@pytest.mark.parametrize(
    "why", ["off", "changed_target", "wrong_request", "oversize_style", "negated"]
)
def test_invalid_or_disabled_direction_does_not_offer_an_action(why):
    assets = [_asset(), _asset(), _asset()]
    draft = _draft(assets)
    snap = build_slide_post_snapshot(draft, _by_id(assets), picture_direction_enabled=why != "off")
    if why == "changed_target":
        snap["slots"][2]["media_id"] = "different-slide"
    output = parse(
        snap,
        request={
            "wrong_request": "Add a title",
            "negated": "Do not " + REQUEST.lower(),
        }.get(why, REQUEST),
        style="a" * 301 if why == "oversize_style" else "Limited cobalt palette",
    )
    result = finish_prepared_chat(draft, None, draft.version, output)
    assert result.picture_direction is None
    assert result.draft is None
    if why != "wrong_request":
        assert "No images were generated" in result.reply
