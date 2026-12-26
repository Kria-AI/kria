"""Where a joke may play (KRI-1826), without a database.

P1 the clip ends at the reaction and never starts before its words.
P2 a cut moves both ends; one that takes a word out, or leaves under 1.5 s, gives the speaker back.
   Parts in another order take the room along with the words.
P3 a scene that pauses the video between the words and the reaction leaves only the later part.
P4 a card moved out of the room comes back in; one inside is left exactly as it is.
P5 the cue sound starts inside its clip, moves with it and goes with it; other cards and sounds are
   never touched.
P6 a rejected or unknown joke is taken out.
P7 a second card with the same file is hers and stays, until she says no to the joke.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.services import punchline
from app.services.punchline import Card, pieces, room, settle

QUOTE = "beyninin içinde ot olması"
WORDS = [
    {"text": "demek", "start_s": 44.9, "end_s": 45.3},
    {"text": "beyninin", "start_s": 45.4, "end_s": 46.0},
    {"text": "içinde", "start_s": 46.0, "end_s": 46.5},
    {"text": "ot", "start_s": 46.5, "end_s": 46.8},
    {"text": "olması.", "start_s": 46.8, "end_s": 47.5},
    {"text": "Yani", "start_s": 48.6, "end_s": 48.9},
]
ANCHOR = {"quote": QUOTE, "said_at_s": 45.4, "reaction_s": 47.5}
GROUP = punchline.group_of("one")
WHOLE = pieces([(0.0, 60.0)], [])


def _room(cut=WHOLE, words=WORDS, **anchor):  # noqa: ANN001, ANN003, ANN202
    where = room({**ANCHOR, **anchor}, words, cut)
    return where.reason or pytest.approx((where.earliest_s, where.latest_s))


def _settle(cards, sounds=(), *, cut=WHOLE, anchors=None):  # noqa: ANN001, ANN202
    anchors = {GROUP: ANCHOR} if anchors is None else anchors
    return settle(cards, sounds, anchors=anchors, words=WORDS, cut=cut)


def test_p1_the_reaction_is_the_end_of_the_phrase_and_the_silence_says_so():
    assert punchline.phrase(WORDS, QUOTE, 45.4) == (1, 4)
    assert punchline.reaction(WORDS, 4) == (47.5, "pause")
    assert punchline.reaction(WORDS, 1) == (46.0, "words")
    assert _room() == (45.4, 47.5)


@pytest.mark.parametrize(
    ("keep", "want"),
    [
        ([(0, 10), (20, 60)], (35.4, 37.5)),  # before the words
        ([(0, 46.0), (46.3, 60)], (45.4, 47.2)),  # inside a word: both ends stay on it
        ([(0, 47.3), (48.5, 60)], (45.4, 47.3)),  # the reaction frame itself
        ([(0, 45.2), (45.9, 60)], (45.2, 46.8)),  # the start of the first word
        ([(0, 46.0), (46.5, 60)], "words_changed"),  # a whole word
        ([(0, 45.9), (46.1, 46.55), (47.1, 60)], "too_short"),
        ([(0, 40), (50, 60)], "words_changed"),
    ],
)
def test_p2_the_room_follows_the_cut(keep, want):
    assert _room(pieces(keep, [])) == want


def test_p2_new_words_or_the_same_words_elsewhere_are_not_the_phrase():
    other = [{**w, "text": "kafamın"} if w["text"] == "beyninin" else w for w in WORDS]
    assert _room(words=other) == "words_changed"
    assert _room(said_at_s=20.0) == "words_changed"
    assert _room(reaction_s=46.5) == "too_short"


@pytest.mark.parametrize(
    ("pause_at", "want"),
    [(10.0, (48.4, 50.5)), (45.9, (48.9, 50.5)), (46.5, "too_short"), (47.5, (45.4, 47.5))],
)
def test_p3_a_scene_that_pauses_the_video(pause_at, want):
    pause = SimpleNamespace(at_take_s=pause_at, duration_s=3.0)
    assert _room(pieces([(0.0, 60.0)], [pause])) == want


@pytest.mark.parametrize(
    ("order", "want"),
    [
        ([(30, 60), (0, 30)], (15.4, 17.5)),
        ([(47, 60), (0, 47)], "too_short"),  # the reaction plays first, apart from the words
        ([(45.7, 60), (0, 45.7)], (0.0, 1.8)),  # only the part that runs into the reaction
        ([(0, 60), (0, 60)], (45.4, 47.5)),  # said twice: the first time, not all in between
        ([(46.5, 60), (0, 60)], (58.9, 61.0)),  # the whole phrase, not its end alone
        # Both reach the reaction from the first word; the first one has a second cut out of it.
        ([(45.0, 45.6), (46.6, 60), (0, 60)], (59.4, 61.5)),
    ],
)
def test_p2_parts_in_another_order_keep_the_room_on_the_words(order, want):
    at, cut = 0.0, []
    for start, end in order:
        cut.append(punchline.Piece(start, end, at))
        at += end - start
    assert _room(tuple(cut)) == want


@pytest.mark.parametrize(
    ("card", "want"),
    [
        ((45.5, 47.5), (45.5, 47.5)),
        ((45.6, 46.4), (45.6, 46.4)),  # the creator's own short trim
        ((44.0, 46.0), (45.4, 47.4)),
        ((46.5, 48.5), (45.5, 47.5)),
        ((45.0, 48.0), (45.4, 47.5)),
        ((10.0, 12.0), (45.4, 47.4)),
    ],
)
def test_p4_a_card_is_moved_only_as_far_as_it_must(card, want):
    done = _settle([Card(*card, GROUP)])
    assert done.cards == [pytest.approx(want)]
    assert done.changed is (card != want)


def test_p4_a_moved_card_keeps_clear_of_other_cards():
    other = Card(45.0, 45.7, None)
    assert _settle([other, Card(46.5, 48.5, GROUP)]).cards == [(45.0, 45.7), (45.7, 47.5)]
    wide = Card(45.0, 46.9, None)
    assert _settle([wide, Card(46.5, 48.5, GROUP)]).cards == [(45.0, 46.9), None]


def test_p5_the_cue_follows_the_clip_and_nothing_else_moves():
    cards = [Card(1.0, 3.0, None), Card(46.5, 48.5, GROUP)]
    done = _settle(cards, [(2.0, None), (46.7, GROUP)])
    assert (done.cards[0], done.sounds) == ((1.0, 3.0), [2.0, 45.7])
    gone = _settle(cards[:1], [(2.0, None), (46.7, GROUP)])
    assert gone.sounds == [2.0, None] and gone.changed
    assert not _settle([cards[0]], [(2.0, None)]).changed


@pytest.mark.parametrize(
    ("card", "at", "want"),
    [
        ((45.4, 47.0), 47.3, 45.4),  # only the card was dragged: the sound was left behind it
        ((45.4, 47.0), 47.0, 45.4),  # the second the speaker is back
        ((45.8, 47.5), 45.5, 45.8),  # and before it
        ((45.4, 47.0), 46.2, 46.2),  # her own place for it inside the clip
        ((46.5, 48.5), 48.4, 47.4),  # it moves with the clip
    ],
)
def test_p5_the_cue_starts_inside_its_clip(card, at, want):
    done = _settle([Card(*card, GROUP)], [(at, GROUP)])
    assert done.sounds == [pytest.approx(want)]
    assert done.changed is (at != want)


def test_p5_the_cue_of_a_clip_in_two_parts_may_start_in_either():
    parts = [Card(45.4, 46.2, GROUP), Card(46.2, 47.4, GROUP)]
    assert _settle(parts, [(46.8, GROUP)]).sounds == [46.8]


@pytest.mark.parametrize("anchors", [{}, {GROUP: {**ANCHOR, "rejected": True}}])
def test_p6_a_rejected_or_unknown_joke_goes_back_to_the_speaker(anchors):
    done = _settle([Card(45.5, 47.5, GROUP)], [(45.5, GROUP)], anchors=anchors)
    assert (done.cards, done.sounds) == ([None], [None])


def test_p6_a_card_that_lost_its_group_is_known_by_its_file():
    row = {"id": "a", "start_s": 46.5, "end_s": 48.5, "src_gcs_path": "clip.mp4"}
    anchors = {GROUP: {**ANCHOR, "paths": ["clip.mp4"]}}
    (card,), _, changed = punchline.settle_rows([row], [], anchors=anchors, words=WORDS, cut=WHOLE)
    assert changed and card["effect_group_id"] == GROUP
    assert (card["start_s"], card["end_s"]) == (45.5, 47.5)
    plain = [{**row, "src_gcs_path": "photo.jpg"}]
    assert punchline.settle_rows(plain, [], anchors=anchors, words=WORDS, cut=WHOLE)[0] == plain


def test_p6_a_cue_that_lost_its_group_is_known_by_its_id_and_her_own_sound_stays():
    cue = {"id": "cue", "sound_effect_id": "pop", "at_s": 46.7}
    hers = {**cue, "id": "hers"}
    anchors = {GROUP: {**ANCHOR, "cues": ["cue"]}}
    card = {"id": "a", "start_s": 46.5, "end_s": 48.5, "effect_group_id": GROUP}
    where = {"anchors": anchors, "words": WORDS, "cut": WHOLE}
    _, sounds, _ = punchline.settle_rows([card], [cue, hers], **where)
    assert sounds == [{**cue, "at_s": 45.7, "effect_group_id": GROUP}, hers]
    assert punchline.settle_rows([], [cue, hers], **where) == ([], [hers], True)


HERS = {"id": "hers", "start_s": 20.0, "end_s": 22.0, "src_gcs_path": "clip.mp4"}
KNOWN = {**ANCHOR, "paths": ["clip.mp4"], "cards": ["joke"]}


@pytest.mark.parametrize("grouped", [True, False], ids=["group", "phone dropped the group"])
def test_p7_a_copy_she_placed_herself_stays_while_the_joke_is_approved(grouped):
    joke = {**HERS, "id": "joke", "start_s": 45.5, "end_s": 47.5}
    where = {"words": WORDS, "cut": WHOLE}
    sent = {**joke, "effect_group_id": GROUP} if grouped else joke
    rows, _, changed = punchline.settle_rows([HERS, sent], [], anchors={GROUP: KNOWN}, **where)
    assert rows == [HERS, {**joke, "effect_group_id": GROUP}]
    assert changed is not grouped
    alone = punchline.settle_rows([HERS], [], anchors={GROUP: KNOWN}, **where)
    assert alone == ([HERS], [], False)
    changed_words = [{**w, "text": "kafamın"} if w["text"] == "beyninin" else w for w in WORDS]
    gone = punchline.settle_rows(
        [HERS, sent], [], anchors={GROUP: KNOWN}, words=changed_words, cut=WHOLE
    )
    assert gone[0] == [HERS]


def test_p7_after_a_rejection_no_copy_of_the_clip_stays():
    no = {GROUP: {**KNOWN, "rejected": True}}
    photo = {**HERS, "id": "joke", "src_gcs_path": "photo.jpg"}
    rows, _, changed = punchline.settle_rows([HERS, photo], [], anchors=no, words=WORDS, cut=WHOLE)
    assert changed and rows == [photo]
