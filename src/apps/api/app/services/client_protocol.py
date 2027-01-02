"""The calling native app's declared wire protocol, for the current request.

`X-Kria-Client-Protocol` is the only per-build signal the server gets. Editor
capability maps are computed deep inside helpers that never see the request, so
the request middleware (`app.main.request_correlation`) records the parsed
header here and rollout gates that must keep OLDER app builds closed (KRI-281)
read it back.

Outside an HTTP request (Celery workers, sync runtime approvals, scripts) there
is no app build to qualify, so `in_http_request()` is False and such gates
apply their server-side checks only; inside a request a missing or low protocol
fails the gate closed.
"""

from __future__ import annotations

from contextvars import ContextVar, Token

from app.services.editor_limits import CAPTION_SIZE_EARLIER_MAX_PX, CAPTION_SIZE_MAX_PX

# KRI-898: where `decide_approval` records the approving app build on the render execution
# (read back by `_claim_approval_dispatch`, stamped on the Job as `creator_client_protocol`).
APPROVAL_CLIENT_PROTOCOL_FIELD = "approval_client_protocol"
# KRI-1558 (Tadic, #prs 2026-11-26): what the calling build says it can draw, beside its protocol.
# A protocol number alone also admits other branches' builds that took the same number, so a
# feature whose renderer must be present (speaker sections) is offered only to a build that names
# it in `X-Kria-Client-Features` (comma-separated `MediaCapability` tokens). Recorded on the
# approval like the protocol, and stamped on the Job as `creator_client_features`.
CLIENT_FEATURES_HEADER = "X-Kria-Client-Features"
APPROVAL_CLIENT_FEATURES_FIELD = "approval_client_features"
SPEAKER_SECTIONS_FEATURE = "speakerSections"
# KRI-1709: a build at `scene_set_min_client_protocol` that has no scene card would show nothing
# for a `scene_set` event, so scene routes and events are for a build that names the card here.
SCENE_SETS_FEATURE = "sceneSets"
SCENE_ALPHA_FEATURE = "sceneAlpha"
# KRI-1715: a build that locks a scene playing as its own part of the video (a `segment` row) and
# previews the take paused for it.
SCENE_SEGMENTS_FEATURE = "sceneSegments"
# KRI-1717: a build that shows a generated scene as a clip of a Montage at its own length, muted
# and locked like a segment row.
SCENE_CLIPS_FEATURE = "sceneClips"
# KRI-1778 (Tadic, #prs 2026-12-07): a build whose editor previews a Talking caption in one-row
# pieces at the creator's size (`CaptionLineFit`), so the server may save the same pieces.
CAPTION_PIECES_FEATURE = "captionPieces"
# KRI-1955: a build whose editor previews every caption of a Talking sentence at one size, set by
# its longest word (`CaptionLineFit.sentence`), so the server may save them so.
CAPTION_SENTENCE_SIZE_FEATURE = "captionSentenceSize"
# KRI-1816: a build whose choice card has a field per row, so the story question (what happened in
# each part of the day) can be asked of it (`story_context_ask`).
STORY_CONTEXT_FEATURE = "storyContext"
# KRI-1822: a build with the "Make clip" card and the editor's list of versions.
GENERATED_CUTAWAYS_FEATURE = "generatedCutaways"
# KRI-1826: the app shows a joke idea for approval, its reaction and its cue sound.
PUNCHLINE_FEATURE = "punchlineClips"
# KRI-1817: a build that reads and writes `effect_groups`. Any other build's Save keeps them.
EFFECT_GROUPS_FEATURE = "effectGroups"
# A build whose generated-media notice says that a piece of footage may be sent.
CLIP_EDITS_FEATURE = "clipEdits"
# A build whose notice says that the whole clip may be sent, not only its first five seconds.
LONG_CLIP_EDITS_FEATURE = "longClipEdits"
# A build that draws the card of one look for the whole video (`services/visual_looks.py`).
VISUAL_LOOKS_FEATURE = "visualLooks"
# The app shows a changed clip in a Talking or Voiceover edit, where it is a group of its own.
SPOKEN_CLIP_EDITS_FEATURE = "spokenClipEdits"
# A build that plays a see-through scene in the Visuals lane (`services/visual_graphics.py`).
VISUAL_GRAPHICS_FEATURE = "visualGraphics"
_MAX_CLIENT_FEATURES = 32
CAPTION_STYLE_SCOPE_PROTOCOL = 25
RENDERED_TIMELINE_CLOCK_PROTOCOL = 26
# The app build skipped 26 and went straight to 27: the first build that decodes
# `speaker_background`.
SPEAKER_BACKGROUND_PROTOCOL = 27
# The first build that decodes the `clipTilt` capability (`TimelineClip.backdrop`).
CLIP_TILT_PROTOCOL = 28
# The first build whose compositor turns a placed picture card by its clip's rotation (KRI-1141).
CARD_TILT_PROTOCOL = 30

# The first build that decodes a clip backdrop of kind `media` (the `clipBackdropMedia`
# capability).
CLIP_BACKDROP_MEDIA_PROTOCOL = 31

# The first build that decodes a clip tilt row's `zoom` (KRI-1169). An older build reads the
# row's unknown key as no tilt and would erase the zoom on its next Save.
# The first build that decodes and round-trips a tilt's `zoom` (KRI-1170). Below it the key is
# an unknown field a build drops on its next save.
TILT_ZOOM_PROTOCOL = 33

# Qendresa item 12: the first build whose editor reads `caption_meta.shape` (a caption box and
# the dimmed not-yet-spoken word), so its preview and editor export match the rendered captions.
CAPTION_SHAPE_PROTOCOL = 36

# Qendresa item 15: the first build whose editor keeps a card marked `caption_clear` below y 0.62
# (older editors pull every card centre up to 0.62, onto the Q1 captions).
CARD_LAYOUT_PROTOCOL = 40

# Qendresa item 16: the first build that decodes `speaker_background.full_screen_windows` (the
# `speakerFrameWindows` capability: the speaker full screen in their own take, then the corner).
SPEAKER_FULL_OPENING_PROTOCOL = 41

# Qendresa item 18: the first build that decodes `speaker_background.focus` /
# `windows[i].focus` (the `backgroundFocus` capability: the picture aimed at its text column).
BACKGROUND_FOCUS_PROTOCOL = 42

# KRI-1264: the first build that decodes a placed picture card's `visual_placement.editor_style`
# (a Talking card's zoom and animation) and edits them. 46 is the split-screen build (KRI-1231).
CARD_STYLE_PROTOCOL = 44

# KRI-1291: the first protocol whose every build leads the cleanup card with "Keep original
# speech" on `speech_cleanup.recommended_choice` (KRI-971). That card (#2164) merged while the
# protocol was 42 and #2163 raised it to 44 after it, so a 42 build may still lead with cleanup.
KEEP_ORIGINAL_CARD_PROTOCOL = 44

# KRI-1253: the first build that asks the creator before it sends a suggestion card whose action
# is `async_generate` (a tap that spends). An older build would spend on one touch.
GENERATED_CARD_CONSENT_PROTOCOL = 45

# KRI-1231: the first build that decodes and edits split-screen sections. TestFlight 1926 is 45.
SPLIT_SCREEN_PROTOCOL = 46

# KRI-1335: the first build that decodes `collapse_empty_panels` on a split section (the
# `splitCollapse` capability): ended panels give their height to the panels still playing. An
# older build would draw the fixed layout and drop the field on its next Save.
SPLIT_COLLAPSE_PROTOCOL = 47

# KRI-1350: the first build that decodes and draws `color_moments` / `end_fade` (48: after
# KRI-1335's split collapse at 47).
COLOR_MOMENTS_PROTOCOL = 48

# KRI-720: the first build whose editor preview cuts every take of a several-take Talking edit from
# the receipt's `phone_talking_multi_clip.speaker_removed` rows. An older build cuts only the first
# take and would play the others uncut, so `several_take_preview_gate` serves it the receipt with no
# `speaker_media_ids`, the shape every build since protocol 11 answers with the finished video.
# 47 (split panels collapse) and 48 (colour moments) come first; protocol numbers are cumulative.
SPEAKER_REMOVED_PROTOCOL = 49

# KRI-1421: the first build that decodes, draws and edits a split panel's blank block
# (`media_kind: "blank"` slots and recipe `blanks`, the `splitBlankPanel` capability). An older
# build cannot decode a slot with no `clip_index`, so its Save would erase the block.
SPLIT_BLANK_PANEL_PROTOCOL = 51

# Two-language captions: the first build that draws, moves, styles and keeps the translated
# caption line (cue `translation` + `caption_meta.translation`, its own editor track). An older
# build would drop the line on Save, so `dual_captions_planned_for` offers it only to this build.
DUAL_CAPTIONS_PROTOCOL = 52

# KRI-1562: the first build that ducks a music-role track under `audio.speech_windows` (the
# `speechDuck` capability). An older build would decode the recipe, ignore the windows and play
# full-level music over the creator's voice, so it is told to update instead.
SPEECH_DUCK_PROTOCOL = 53

CLIP_ORDER_CARD_PROTOCOL = 54

# KRI-1581: the first build that decodes and draws a text layer's `scrim` and `srgb_blend`, and
# whose editor reads a row's `shadow_blur`, `shadow_offset_y`, `scrim` and `text_language` (the
# `textDesigns` capability). An older build would refuse the recipe, or redraw the design with the
# standard shadow in its editor.
INFORMATIVE_TEXT_DESIGNS_PROTOCOL = 55

# KRI-1582: the first build that reads `choice_question` version 2, whose options carry a
# `preview` it draws over the creator's own clip. A 55 build gets the design picker as
# text-only cards.
TEXT_DESIGN_PICKER_PROTOCOL = 56

INTRO_STYLES_PROTOCOL = 57

# The first build that draws a clip's `dim` (the `clipDim` capability) and keeps a row's `dim`
# on Save; an older build would fail the whole recipe on the unknown token.
CLIP_DIM_PROTOCOL = 58

# KRI-1558: the first build that draws the speaker's layout per section
# (`speaker_background.layout_windows`, the `speakerSections` capability) and plays a take split
# with nothing removed as one shot (no declick at the join, the cut-out carries on). An older
# build keeps one layout for the whole video and is told to update for a recipe that has more.
SPEAKER_SECTIONS_PROTOCOL = 59

RESEARCH_SELECTION_PROTOCOL = 60

OVERLAY_SET_PROTOCOL = 61

# KRI-1615 stage B: the first build that parses an intro-styles option's `cards` (her own
# photos laid out with the title) and applies them as media overlays. An older build is never
# sent a card option.
INTRO_CARDS_PROTOCOL = 62

# KRI-1616: the first build whose "Try intro styles" reads a card on a sticker slot (`sticker_N`,
# one of her own transparent images) and draws it with its alpha in the tile and the live
# preview. The export needs nothing new (overlay stills keep their alpha since KRI-174); a 62
# build would drop the look (its card parser takes `prop_N` slots only), so it is never sent one.
INTRO_STICKERS_PROTOCOL = 63

# KRI-1616: the first build that reads intro cards and preview boxes hanging past the frame
# edge, lets her drag a card's centre past the frame within the bleed bound
# (`portable_visual.EDGE_BLEED_KEEP_ON_CANVAS`) and whose engine draws such a placement. An older
# build refuses a preview box outside the frame (every tile loses its preview) and a placement
# centred outside [0, 1] (`invalidTimeline`), so it gets no bleed look, its Saves keep centres
# in [0, 1] and a bled recipe answers it 426.
INTRO_EDGE_BLEED_PROTOCOL = 64

# The first build that draws and preserves creative three-panel montage layouts.
# The capability header is required too, because a branch can share protocol 65
# without carrying the renderer.
MONTAGE_LAYOUTS_PROTOCOL = 65
MONTAGE_LAYOUTS_FEATURE = "montageLayouts"

LANDSCAPE_INTRO_PREVIEW_PROTOCOL = 66

SCENE_SET_PROTOCOL = 67
SLIDE_PICTURE_DIRECTION_PROTOCOL = 68

# KRI-1737: the first build whose editor previews a take paused for a scene and locks the
# scene's row (it also names sceneSegments).
SCENE_SEGMENTS_PROTOCOL = 69

# KRI-1746: the first build that accepts an editor overlay plan of up to 20 rows. Older builds
# refuse a whole plan of more than six, so they are still planned at most six.
DENSE_OVERLAY_PLAN_PROTOCOL = 70

PHOTO_OVERLAYS_PROTOCOL = 71

SCENE_ALPHA_PROTOCOL = 72

EDITORIAL_LAYOUTS_PROTOCOL = 73

# KRI-1778: the first build whose editor previews Talking captions in one-row pieces at the
# creator's size. Older builds preview the KRI-1570 rule (a whole cue shrunk to fit), so the
# server keeps that rule for them (`phone_captions.one_row_caption_pieces`).
CAPTION_PIECES_PROTOCOL = 74

# KRI-1779: the first build whose caption size slider and pinch go up to `CAPTION_SIZE_MAX_PX`.
# Chat sizes captions past `CAPTION_SIZE_EARLIER_MAX_PX` only for it (`chat_caption_size_max_px`).
LARGE_CAPTION_SIZE_PROTOCOL = 75

REPLY_DETAILS_PROTOCOL = 76

STORY_CONTEXT_PROTOCOL = 77

GENERATED_CUTAWAYS_PROTOCOL = 78

# Edit a spoken montage while preserving the separate voice and photo tracks.
SPEECH_MONTAGE_EDITOR_PROTOCOL = 79

# The first build that draws a clip's own `grade` (the `clipGrade` capability, KRI-1828). An older
# one cannot read a recipe that has one.
CLIP_GRADE_PROTOCOL = 80

# KRI-1955: the first build whose editor previews a Talking sentence at one size. Older builds keep
# each over-wide word at its own size (`phone_captions.one_size_per_sentence`).
CAPTION_SENTENCE_SIZE_PROTOCOL = 81

# KRI-1996: the first build that draws Golden Hour on any video clip, not only an exact-canvas one.
PHONE_CLIP_LOOK_PROTOCOL = 82

# KRI-1997: the first build that draws a held zoom-in and shows Camera FX on an iPhone edit.
PHONE_CAMERA_PULSE_PROTOCOL = 83


def chat_caption_size_max_px() -> int:
    """The largest caption size chat may set for the build that sent the message (KRI-1779).

    An older build's size slider and pinch stop at `CAPTION_SIZE_EARLIER_MAX_PX`, so chat stays
    there for it, and for a message that declares no build; its prompt is unchanged too."""
    protocol = current_client_protocol()
    if protocol is not None and protocol >= LARGE_CAPTION_SIZE_PROTOCOL:
        return CAPTION_SIZE_MAX_PX
    return CAPTION_SIZE_EARLIER_MAX_PX


def caption_style_scope_supported() -> bool:
    protocol = current_client_protocol()
    return (
        not in_http_request() or protocol is not None and protocol >= CAPTION_STYLE_SCOPE_PROTOCOL
    )


_client_protocol: ContextVar[int | None] = ContextVar("kria_client_protocol", default=None)
_in_http_request: ContextVar[bool] = ContextVar("kria_in_http_request", default=False)
_client_features: ContextVar[frozenset[str]] = ContextVar(
    "kria_client_features", default=frozenset()
)


def parse_client_features(value: object) -> frozenset[str]:
    """``X-Kria-Client-Features`` (or a stored list) read back: well-formed tokens only."""
    if isinstance(value, str):
        raw = value.split(",")
    elif isinstance(value, (list, tuple, frozenset, set)):
        raw = list(value)
    else:
        return frozenset()
    tokens = (str(item).strip() for item in raw[:_MAX_CLIENT_FEATURES] if isinstance(item, str))
    return frozenset(t for t in tokens if t and len(t) <= 40 and t.isascii() and t.isalnum())


def set_client_features(value: object) -> None:
    """Record what the calling build advertises (missing or malformed = nothing)."""
    _client_features.set(parse_client_features(value))


def current_client_features() -> frozenset[str]:
    return _client_features.get()


def set_client_protocol(value: int | None) -> None:
    """Record the declared protocol and mark the context as an HTTP request."""
    _client_protocol.set(value)
    _in_http_request.set(True)


def bind_sending_build(value: int | None) -> Token[int | None]:
    """A worker acting on a message reads the protocol of the app build that sent it.

    Only the protocol is bound: ``in_http_request()`` stays False, so request-only gates
    (the 426s on Save) still never fire in a worker, while capability maps that require
    a qualifying build (``editor_capabilities.caption_animation``) see the sender.
    """
    return _client_protocol.set(value)


def unbind_sending_build(token: Token[int | None]) -> None:
    _client_protocol.reset(token)


def clear_request_context() -> None:
    _client_protocol.set(None)
    _in_http_request.set(False)
    _client_features.set(frozenset())


def current_client_protocol() -> int | None:
    return _client_protocol.get()


def in_http_request() -> bool:
    return _in_http_request.get()


def cleanup_card_ignores_keep_original() -> bool:
    """KRI-1291: the calling native build's cleanup card leads with "Clean up speech" whatever
    `recommended_choice` says. The web and work outside a request declare no build: False."""
    protocol = current_client_protocol()
    return protocol is not None and protocol < KEEP_ORIGINAL_CARD_PROTOCOL
