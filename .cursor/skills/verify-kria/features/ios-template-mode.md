# Template mode

Template mode was a creator flow that dropped clips into a viral template. The iPhone app does not offer it. A new video starts from a format card: Montage, Voiceover, Talk to camera, or Slider.

## Sub-features

- `template-chooser` would be a Template card on the format carousel.
- `template-web` is the removed public page. Follow [Template mode (web)](./template-mode.md) for `/templates`.

## How to get to it (user POV)

- Open projects, choose New chat, and look at "What are we making?".
- There is no Template card and no other control named Template on that screen.
- An operator still has a web template dashboard at `/admin`. That is not this iPhone screen.

## Driving it with verify-kria

Preconditions:

- `ios-doctor` reports `doctor_ok=1`.
- The drive uses the same Debug chat fixture as creation so the format carousel is on screen without an API.

- **Open the only chooser.** `ios-drive template-mode` opens projects, starts a new chat, and waits for `format-montage`. Shot `01-formats.png`.
- **Confirm it is absent.** The drive asserts `format-template` does not exist and no control's label is exactly Template.
- **Proof.** `evidence/template-mode/result.txt` has `verdict=unreachable` and a reason that names the format carousel. Exit 0 means the absence was recorded. It does not mean a template accepted clips.

## Gotchas

- If a Template card appears, the command exits non-zero. The map is then stale and this file needs a real drive of that card.
- Do not count a Montage selection as template mode.
- Clip-to-slot matching, when it still exists, is an operator and server behavior. The iPhone UI covered here does not perform it.
- The web probe remains `verify-kria drive template-mode` against `/templates`, which is 404 in this tree.
