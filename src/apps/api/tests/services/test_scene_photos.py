"""Real photos in generated scenes: the failure list in ``app/services/scene_photos.py`` (S1-S10)
and the designer's draw check. No network: Wikimedia and storage are replaced; every row names the
bad outcome it guards, written before the code.
"""

from __future__ import annotations

import io
import uuid
from types import SimpleNamespace

import pytest
from PIL import Image

from app.agents.scene_designer import SceneDesignInput, ScenePhotoOffer, photo_offer
from app.agents.scene_proposer import ProposedScene, SceneProposerOutput
from app.config import settings
from app.pipeline import scene_design_rules as rules
from app.pipeline.scene_doc import SceneDoc
from app.services import photo_options as wikimedia
from app.services import scene_photos
from app.services.scene_ideas import propose_scene_ideas


def _option(entity: str, width: int = 1280, height: int = 1600) -> wikimedia.PhotoOption:
    url = f"https://upload.wikimedia.org/wikipedia/commons/a/ab/{entity}.jpg"
    return wikimedia.PhotoOption(
        id=entity,
        thumb_url=url,
        photo_url=url,
        width=width,
        height=height,
        year=2024,
        entity=entity,
    )


def _words() -> list[SimpleNamespace]:
    text = (
        "Okay so here is the thing about my favourite player. Mason Greenwood scored twenty goals "
        "last season and nobody talked about it at all. That is the whole story really and I "
        "think it deserves a lot more attention than it got from everyone watching."
    ).split()
    return [
        SimpleNamespace(text=w, start_s=2.6 + i * 0.4, end_s=2.95 + i * 0.4)
        for i, w in enumerate(text)
    ]


def _ideas(photo_name: str, quote: str = "Mason Greenwood scored twenty goals last season"):
    answer = SceneProposerOutput(
        ideas=[
            ProposedScene(
                sentence=2,
                quote=quote,
                title="Greenwood",
                shows="Greenwood's photo with the goals he scored",
                photo_name=photo_name,
                photo_kind="person",
            )
        ]
    )
    words = _words()
    return propose_scene_ideas(
        words, take_s=words[-1].end_s + 3, language="en", run_agent=lambda _input: answer
    )


@pytest.fixture
def photos_on(monkeypatch):
    monkeypatch.setattr(settings, "scene_photos_enabled", True)


def test_s10_name_matches_spoken_quote_with_turkish_letters_folded() -> None:
    assert scene_photos.name_in_quote("Mason Greenwood", "Mason Greenwood, scored!")
    assert scene_photos.name_in_quote("Çağlar Söyüncü", "caglar soyuncu geldi")
    assert not scene_photos.name_in_quote("Mason Greenwood", "greenwood mason")
    assert not scene_photos.name_in_quote("Rashford", "Mason Greenwood scored")


def test_s2_a_name_not_in_the_quote_never_reaches_the_row(photos_on, monkeypatch) -> None:
    monkeypatch.setattr(scene_photos, "exists", lambda name, kind: True)
    result = _ideas("Marcus Rashford")
    assert [d.reason for d in result.dropped] == ["no_photo"] and not result.ideas


def test_s3_no_single_entity_drops_the_photo_idea(photos_on, monkeypatch) -> None:
    monkeypatch.setattr(scene_photos, "exists", lambda name, kind: False)
    result = _ideas("Mason Greenwood")
    assert [d.reason for d in result.dropped] == ["no_photo"] and not result.ideas


def test_a_real_name_with_a_photo_is_kept_on_the_idea(photos_on, monkeypatch) -> None:
    monkeypatch.setattr(scene_photos, "exists", lambda name, kind: True)
    result = _ideas("Mason Greenwood")
    assert [(i.photo_name, i.photo_kind) for i in result.ideas] == [("Mason Greenwood", "person")]


def test_s1_off_means_the_input_never_offers_photos_and_ideas_carry_none(monkeypatch) -> None:
    monkeypatch.setattr(settings, "scene_photos_enabled", False)
    monkeypatch.setattr(scene_photos, "exists", lambda *_: pytest.fail("looked up while off"))
    result = _ideas("")
    assert result.ideas and result.ideas[0].photo_name == ""


def test_s3_two_entities_for_one_name_give_no_photo(monkeypatch) -> None:
    monkeypatch.setattr(
        scene_photos,
        "_run",
        lambda coro: (coro.close(), [_option("Q1"), _option("Q2")])[1],
    )
    assert scene_photos.candidates("Greenwood", "person") == []


def test_s3_one_entity_prefers_a_portrait_and_drops_small_files(monkeypatch) -> None:
    options = [_option("Q1", 1600, 900), _option("Q1", 900, 1400), _option("Q1", 300, 400)]
    monkeypatch.setattr(scene_photos, "_run", lambda coro: (coro.close(), options)[1])
    found = scene_photos.candidates("Greenwood", "person")
    assert [(o.width, o.height) for o in found] == [(900, 1400), (1600, 900)]


def _jpeg(size=(1200, 800), orientation: int | None = None) -> bytes:
    image = Image.new("RGB", size, (200, 30, 30))
    exif = Image.Exif()
    if orientation:
        exif[0x0112] = orientation
    out = io.BytesIO()
    image.save(out, format="JPEG", exif=exif)
    return out.getvalue()


def test_s6_a_sideways_jpeg_is_stored_upright_as_a_png() -> None:
    png, width, height = scene_photos._png(_jpeg((1200, 800), orientation=6))  # noqa: SLF001
    assert Image.open(io.BytesIO(png)).format == "PNG"
    assert (width, height) == (800, 1200)


def test_s5_something_that_is_not_a_photo_is_refused() -> None:
    assert scene_photos._png(b"<svg/>") is None  # noqa: SLF001
    gif = io.BytesIO()
    Image.new("RGB", (10, 10)).save(gif, format="GIF")
    assert scene_photos._png(gif.getvalue()) is None  # noqa: SLF001


def test_s9_only_upload_wikimedia_over_https_is_fetched(monkeypatch) -> None:
    monkeypatch.setattr(
        scene_photos.httpx, "Client", lambda **_: pytest.fail("fetched a foreign host")
    )
    for url in (
        "http://upload.wikimedia.org/a.jpg",
        "https://evil.example/a.jpg",
        "https://upload.wikimedia.org.evil.example/a.jpg",
        "file:///etc/passwd",
    ):
        assert scene_photos._download(url) is None  # noqa: SLF001


def _doc(background: dict, nodes: list[dict]) -> SceneDoc:
    return SceneDoc.model_validate(
        {"version": 1, "duration_frames": 90, "background": background, "nodes": nodes}
    )


def test_the_designer_may_draw_the_offered_photo_with_no_ask_and_no_generated_pictures() -> None:
    doc = _doc(
        {"type": "solid", "color": "#F2EFE8"},
        [
            {
                "id": "p",
                "type": "picture",
                "asset_id": "photo",
                "x": 540,
                "y": 440,
                "width": 520,
                "height": 600,
                "fit": "cover",
            }
        ],
    )
    sources = SimpleNamespace(texts=lambda _source: [])
    assert rules.picture_issues(doc, [], 0, sources, photo="photo").issues == []
    refused = rules.picture_issues(doc, [], 0, sources).issues
    assert [i.code for i in refused] == ["picture_not_offered"]


def test_text_straight_on_a_photo_background_is_refused_even_with_no_generated_pictures() -> None:
    doc = _doc(
        {"type": "picture", "asset_id": "photo", "dim": 0.0},
        [
            {
                "id": "t",
                "type": "text",
                "text": "Greenwood",
                "size": 120,
                "width": 800,
                "x": 540,
                "y": 700,
                "color": "#FFFFFF",
            }
        ],
    )
    sources = SimpleNamespace(texts=lambda _source: [])
    issues = rules.picture_issues(doc, [], 0, sources, photo="photo").issues
    assert [i.code for i in issues] == ["text_on_picture"]


def test_the_model_sees_the_photo_by_id_and_shape_never_the_asset() -> None:
    offer = ScenePhotoOffer(
        name="Mason Greenwood", kind="person", width=900, height=1400, asset_id=uuid.uuid4()
    )
    seen = photo_offer(offer)
    assert seen["id"] == "photo" and seen["shape"] == "portrait"
    assert "asset_id" not in seen and str(offer.asset_id) not in str(seen)


def test_photo_styles_reach_the_model_only_when_a_photo_exists() -> None:
    from app.agents.scene_designer import SceneDesignerAgent  # noqa: PLC0415

    agent = SceneDesignerAgent(object())  # type: ignore[arg-type]
    base = dict(language="en", prompt="Greenwood scored twenty goals", passage=[])
    plain = agent.render_prompt(SceneDesignInput(**base))
    with_photo = agent.render_prompt(
        SceneDesignInput(
            **base,
            photo=ScenePhotoOffer(
                name="Mason Greenwood", kind="person", width=900, height=1400, asset_id=uuid.uuid4()
            ),
        )
    )
    assert "photo-wash" not in plain and "photo-card" in with_photo


def test_a_surname_she_said_may_resolve_to_the_full_name_but_not_to_someone_else() -> None:
    assert scene_photos.names_same_person("Rashford", "Marcus Rashford")
    assert scene_photos.names_same_person("Marcus Rashford", "Marcus Rashford")
    assert not scene_photos.names_same_person("Rashford", "Marcus Smith")
    assert not scene_photos.names_same_person("", "Marcus Rashford")


def test_a_photo_idea_whose_scene_never_draws_the_photo_goes_back() -> None:
    doc = _doc(
        {"type": "solid", "color": "#F2EFE8"},
        [
            {
                "id": "t",
                "type": "text",
                "text": "Rashford",
                "size": 120,
                "width": 800,
                "x": 540,
                "y": 700,
                "color": "#101828",
            }
        ],
    )
    assert [i.code for i in rules.photo_issues(doc, "photo", "Marcus Rashford")] == [
        "photo_not_drawn"
    ]
    assert rules.photo_issues(doc, None) == []


def test_a_thumbnail_sized_photo_card_goes_back_and_a_real_card_passes() -> None:
    def card(width: float, height: float) -> SceneDoc:
        return _doc(
            {"type": "solid", "color": "#F2EFE8"},
            [
                {
                    "id": "p",
                    "type": "picture",
                    "asset_id": "photo",
                    "x": 540,
                    "y": 440,
                    "width": width,
                    "height": height,
                    "fit": "cover",
                }
            ],
        )

    assert [i.code for i in rules.photo_issues(card(300, 380), "photo")] == ["photo_too_small"]
    assert rules.photo_issues(card(640, 740), "photo") == []
