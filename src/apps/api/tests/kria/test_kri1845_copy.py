"""KRI-1845 PR A: English lines and raw values in a Turkish chat.

From the ticket (TestFlight 2236, threads 2ca58f36 and 1e13089c) and its Montage comment (threads
205cf2de, f65b533f), read read-only from production:

* item 1: the thinking row's server steps were English in every Turkish turn ("Planning your edit
  from your clips", "Checking the plan against your request", "Reading your request and the
  editor"): `publish_step` got bare English literals;
* item 4: "Yapıldı: iki yazı için renk → #FFD60A.", "white (#FFFFFF)", "'Kamp feneri' büyüttüm
  (72→86.4px)", "flash", "crossfade", "clean altyazı stilini": the reply printed the stored value;
* item 7: the plan's look read "Guided story v2" (a style id).

Real: the editor compile and receipt reply (`compile_editor_ops`, `bind_editor_receipts`,
`reply_from_editor_receipts`), `describe_entry`, the route line writer and the plan blocks, in
the chat's language. No model call.

Ways the fix can fail, each pinned below:
 1. a new progress step is added as a bare English literal (a source scan of every call);
 2. a step is localized in the catalog but its Turkish never reaches the row;
 3. a colour still prints its code, or a colour with no clear family prints one (FM2);
 4. a size still prints pixels, or says the wrong direction;
 5. a transition or caption style prints its stored id;
 6. a look prints its style id with a version number;
 7. German gets the English word (catalog miss).
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from app.config import settings
from app.kria import plan_payloads
from app.kria.reply_language import reply_language_for
from app.kria.route_capabilities import _lines
from app.services.kria_editor_ops_diff import DiffEntry, DiffTarget, describe_entry
from tests.kria.test_kri558_editor_receipts import ROWS, _patch, _req, _turn

_APP = Path(__file__).resolve().parents[2] / "app"


@pytest.fixture
def german(monkeypatch):
    monkeypatch.setattr(settings, "kria_german_replies_enabled", True)


# ------------------------------------------------------------------- item 1: progress steps


def _bare_step_calls() -> list[str]:
    """Every `publish_step(...)` whose label is an English literal or f-string, as its text."""
    found: list[str] = []
    for path in sorted(_APP.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not (
                isinstance(node, ast.Call)
                and getattr(node.func, "id", getattr(node.func, "attr", None)) == "publish_step"
                and node.args
            ):
                continue
            label = node.args[0]
            if isinstance(label, (ast.Constant, ast.JoinedStr)):
                found.append(ast.unparse(label))
    return found


# KRI-1847 (PR #2836) routes its own step through the catalog; whichever PR lands second drops
# this entry or its own copy.
_ROUTED_ELSEWHERE = {"'Looking up facts for your text'"}


def test_every_progress_step_goes_through_the_chats_language() -> None:
    assert set(_bare_step_calls()) - _ROUTED_ELSEWHERE == set()


@pytest.mark.parametrize(
    ("english", "turkish"),
    [
        ("Planning your edit from your clips", "Kliplerinden düzenlemeni planlıyorum"),
        ("Checking the plan against your request", "Planı isteğinle karşılaştırıyorum"),
        ("Reading your request and the editor", "İsteğini ve editörü okuyorum"),
        ("Writing the reply", "Yanıtı yazıyorum"),
    ],
)
def test_each_step_reads_in_turkish_and_german(english, turkish, german) -> None:
    import json

    from app.kria.copy_catalog import translate

    catalog = json.loads((_APP / "kria" / "copy" / "tr.json").read_text(encoding="utf-8"))
    assert catalog.get("messages", catalog).get(english) == turkish
    assert translate("de", english) not in (None, "", english)


# ------------------------------------------------------------- item 4: colours and sizes

# A blue title, so white, yellow and black are each a change.
TITLE_ROWS = [
    {
        **ROWS[0],
        "id": "opening-title",
        "text": "Bu fener sadece",
        "start_s": 0.0,
        "color": "#2255FF",
    },
    {
        **ROWS[1],
        "id": "opening-title-line-2",
        "text": "ışık vermiyor",
        "start_s": 0.0,
        "color": "#2255FF",
    },
]
TITLE_IDS = ["opening-title", "opening-title-line-2"]


@pytest.mark.parametrize(
    ("hexa", "turkish", "english"),
    [("#FFD60A", "sarı", "yellow"), ("#FFFFFF", "beyaz", "white"), ("#000000", "siyah", "black")],
)
def test_a_colour_is_said_as_a_word_never_a_code(hexa, turkish, english) -> None:
    with reply_language_for("tr"):
        _receipts, reply, _ = _turn(
            [_req("style", "Başlığı renklendir", scope="title")],
            [_patch(TITLE_IDS, {"color": hexa})],
            rows=TITLE_ROWS,
        )
    assert turkish in reply and "#" not in reply
    _receipts, reply, _ = _turn(
        [_req("style", "Recolour the title", scope="title")],
        [_patch(TITLE_IDS, {"color": hexa})],
        rows=TITLE_ROWS,
    )
    assert english in reply and "#" not in reply


def test_german_names_the_colour_in_german(german) -> None:
    with reply_language_for("de"):
        _receipts, reply, _ = _turn(
            [_req("style", "Titel gelb", scope="title")],
            [_patch(TITLE_IDS, {"color": "#FFD60A"})],
            rows=TITLE_ROWS,
        )
    assert "gelb" in reply and "yellow" not in reply and "#" not in reply


def test_a_size_says_bigger_or_smaller_without_pixels() -> None:
    with reply_language_for("tr"):
        _r, bigger, _ = _turn([_req("style", "Yazıyı büyüt")], [_patch(["a"], {"size_scale": 1.2})])
        _r, smaller, _ = _turn(
            [_req("style", "Yazıyı küçült")], [_patch(["a"], {"size_scale": 0.8})]
        )
    assert "büyüttüm" in bigger and "px" not in bigger and "→" not in bigger
    assert "küçülttüm" in smaller and "px" not in smaller and "→" not in smaller


def test_a_resize_that_grows_one_text_and_shrinks_another_claims_neither() -> None:
    targets = (
        DiffTarget("a", "text", None, "Lisbon", 64.0, 80.0),
        DiffTarget("b", "text", None, "Porto", 64.0, 48.0),
    )
    with reply_language_for("tr"):
        phrase = describe_entry(DiffEntry("text", "size", targets), live_text_count=3)
    assert "yeniden boyutlandı" in phrase
    assert "büyüttüm" not in phrase and "küçülttüm" not in phrase and "px" not in phrase


# ---------------------------------------------- item 4: transitions and caption styles


def _transition(kind: str) -> DiffEntry:
    return DiffEntry(
        "transition",
        "after",
        (DiffTarget("clip-1", "clip", "clip-1", "Clip 1", ("cut", 0.0), (kind, 0.3)),),
    )


@pytest.mark.parametrize(
    ("kind", "turkish"),
    [("flash", "Flaş"), ("crossfade", "Çapraz geçiş"), ("dip_to_black", "Siyaha geçiş")],
)
def test_a_transition_is_named_as_the_editor_names_it(kind, turkish) -> None:
    with reply_language_for("tr"):
        phrase = describe_entry(_transition(kind))
    assert turkish in phrase and kind not in phrase


def test_a_caption_style_is_named_not_its_id() -> None:
    with reply_language_for("tr"):
        line = _lines.caption_style("clean", {})
    assert line is not None and "clean" not in line and "Temiz" in line


# ---------------------------------------------------------------- item 7: look names


def test_a_look_never_shows_its_style_id() -> None:
    with reply_language_for("tr"):
        block = plan_payloads.look_name("guided_story_v2")
    assert "v2" not in block and "_" not in block and "Guided" not in block


def test_an_unknown_look_drops_its_version_and_underscores() -> None:
    assert plan_payloads.look_name("bold_minimal_v3") == "Bold minimal"
