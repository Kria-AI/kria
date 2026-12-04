# KRI-1759: "Let Kria decide" is the editor's "Let Kria choose"

## Request

In the "Make overlays" sheet, "Let Kria decide" showed three fixed prompts: the
project title plus "soft morning light", "close detail, warm window light" and
"golden hour, long shadows". Nothing read the video. The owner approved one flow:
make all the options, the creator selects, Kria places the selected ones.

## Acceptance, written before the change

1. With a video the editor can plan from, "Let Kria decide" (sheet and chat card)
   opens the editor's Generate media panel on "Let Kria choose".
2. The plan is requested on arrival, once, from the video (`mode: automatic`).
3. No picture is generated until the creator taps "Make all pictures".
4. Without a video the editor can plan from, "Let Kria decide" is not offered.
5. "I'll describe it" and "Describe them" work as before.
6. No fixed prompt is shown or sent.

Wrong results: any picture made without that tap; a second plan request for an
edit that already has a current plan; a saved set with paid pictures lost by the
update.

## Expected observations

`src/apps/ios/Tests/KriaUITests/OverlayChatUITests.swift` states them. The offline
fixture answers `/overlay-plan` with one text row and, for these tests, one planned
picture, and writes the requested mode and request number into the plan message.
