# The illustrated intro of a Montage (KRI-1828)

An opening made from two of the creator's own frames: a clean picture of an object turns into a
drawing, and the drawing becomes the shot her video really opens on. It is an effect group of kind
`illustrated_title` ([`video-groups.md`](video-groups.md)), so the picture, the title, the subtitle,
the stars, the cue sound and the grade are separate parts.

## What can go wrong

Written before the code. `tests/kria/test_illustrated_intro_postgres.py` has the case for each number.

1. A take is bought before the creator saw its price, twice for one tap, or at another price.
2. The provider's 73 frames at 24 fps are cut short, held on the last picture, or leave the slot a
   frame long or short, so every later clip moves by a frame.
3. A finished clip of another length is used again for free and does not fit the slot.
4. The clip ends on a picture that is not the one the video goes on with: the first clip was
   trimmed or replaced, or the intro was moved from before the clip to over it.
5. Covering moves a clip, a cut or the first spoken word. Inserting moves them by anything but the
   length of the slot.
6. Covering runs past the first clip and hides footage of the next one.
7. The edit's ordinary title is changed, moved or removed with the intro, or the other way round.
8. The second language pays again, stores a second file, or shows the first language's words.
9. Switching the language loses a color, a font, a size, a place or the stars, or a word that was
   changed by hand.
10. A Save, a reopen or Undo loses a part, or leaves the clip without its group.
11. Hiding the title takes the picture with it, or leaves words that are baked into the picture.
12. The framing zooms twice, shows an edge outside the clip, is measured on the wrong file, or
    changes one of the creator's own clips.
13. A control for the colors says something changed when no renderer draws it.
14. An app that cannot show a clip of a Montage places the intro, or its Save leaves a video that
    does not play.
15. A lane an inserted clip would leave on the wrong second (color moments, timed cards, drawings).
16. The switch is off and something is written, or an edit without an intro is stored differently.
17. Another creator's clip, frame or take is used.
