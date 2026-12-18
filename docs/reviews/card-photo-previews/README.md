# KRI-1852: photo previews and part names on the clip-order card

iPhone 17 simulator, UI-test fixture `KRIA_CHAT_CLIP_ORDER=photos*` (`ChatUITestTransport.swift`). The fake server serves
the plan item's Visuals with two real thumbnails (`preview_url`) and an unreachable original (`display_url`, a `.heic`), so a
tile that shows a picture can only have used the thumbnail.

| File | What it shows |
| --- | --- |
| `clip-order-strip-photos-and-parts.png` | Stage strip: photos 2 and 3 show their pictures, videos keep their placeholder, "Christmas market" and "The match" captions over their runs |
| `clip-order-sheet-photos-and-parts.png` | Sheet: photo thumbnails and a section header where the part changes |
| `clip-order-large-preview-photo.png` | Large preview of a photo: "Clip 2 of 5 · Christmas market" |
| `clip-order-strip-largest-text.png` | Same strip at the largest accessibility text size |
| `clip-order-previews-failed.png` | The Visuals read failed: grey tiles, "Some previews didn't load." and "Try again" |
| `clip-order-photos-not-in-visuals.png` | The pool no longer lists the photos: honest placeholders, no failure notice |

## Failure modes (written before the code)

Pool id missing from the Visuals; Visuals read fails; thumbnail URL expired; 15+ items; all photos; no parts; the part
changes at every item; a very long part name; long Turkish text; Dynamic Type XXXL; ids arriving while a read is in
flight; a second card with the same ids; a switch to another plan item. Each is either a unit test in `ClipOrderTests` /
`ClipPoolPreviewsTests` or a `ClipOrderUITests` case (header of `ClipOrderTests.swift`, items 21-26).

## Results

- `ClipOrderTests`, `ClipPoolPreviewsTests` (11 new): all pass.
- `ClipOrderUITests`: five new cases pass (photo tile shows a picture and the parts are named; sheet and large preview show
  the photo; Visuals lists nothing; failed read and "Try again"; largest text size). The existing cases pass, except that
  the two sheet drag tests are timing-sensitive and flaked on a machine at load average 60 to 110; each passed when
  rerun.
- Picture check: a screenshot of the tile; the most common colour covers under half of it. The placeholder is one flat fill
  (over 70%); the negative control (`photos-empty`) asserts that.
