# Reuse a suggested photo at its spoken line

When a creator reuses photos of different players in matching jerseys, each
photo should follow the words in its original suggestion. A cut before a line
should move the placement. A removed, ambiguous or occupied line must not cause
the wrong player to appear. Check decomposed Unicode names, newer unrelated
plans, ordinary uploads and a phone hint that supersedes an old suggestion.

## Results

Both production placement calls received generic player descriptions for five
picked photos. The previous plan had a distinct name and spoken cue for each
one. No photo retained the cue. Only the separately generated badge matched.

A local replay used the five original photo names, import order, earlier plans,
323 timed words and occupied intervals. With model fallback off, the old lookup
matched none. Reusing the prior quotes matched all five. The first quote began
60 ms before the opening title cleared. The photo started when the title ended,
while the same word was still audible. No saved project data was changed.

New iPhone photo imports retain the plan's spoken cue. For earlier imports the
server checks the most recent successful plan before upload for the same item
and job. Recovery requires a unique matching photo suggestion and one spoken
quote. The current edit still has to contain the words. Without plan history,
normal library matching remains available.

The placement, generation, passage and multilingual tests passed 250 checks
with four expected failures. OverlayPhotoTests and OverlayBatchTests passed
18 checks on the iPhone simulator. The project replay checked timing only,
without a new model call or a saved export.

## Chat and editor handoff

The first CI run stopped on two chat tests. The Visuals tray opened the shared
library, while the tests still expected the previous attachment sheet. The
library also lacked the chat action for a planned picture. The main chat now
opens its existing picture question after the library dismisses. The editor
keeps its own generator. Review opens the shared library with the generated
picture selected, waiting for a placement choice.

All four affected OverlayChatUITests passed together on an iPhone 17 Pro
simulator. They cover the chat card, the fallback sheet, the editor's chat and
the results handoff. The Review screenshot showed one selected picture and
“Place 1 in video”. English, German and Turkish localization checks passed.
