# Generated transitions and the loop on the iPhone (KRI-1830, KRI-1831)

The editor's side of the `/plan-items/{item_id}/transitions` and `/plan-items/{item_id}/loop` routes.
The routes, the prices, the checks of a version and the frames it covers belong to the server.

## Where it is

Both are in the clip panel's Transition tab (`CutEffectPanel.swift`):

- a clip with a clip after it offers a transition on that cut;
- the last clip offers the loop, because the loop is the way from that clip back to the first.

`CutEffectCoordinator` holds what the routes answered. It asks them when the tab opens, or when the
edit already has an effect on a cut or a loop. Any other edit sends no request. When the server says
the feature is off, the tab looks as it did before.

## The order of things

1. **Look.** "See if these shots connect" is free. The server's own sentence says whether they do. When
   they do not, the normal cut is the recommendation, and adding a transition is the second choice.
2. **Place.** Adding one changes no picture: the normal cut plays until a version is used.
3. **Price.** The idea is asked for in short fields, with starters. "See price" buys nothing.
4. **Make.** One tap approves that price for that idea. Changing a word takes the approval back.
5. **Compare.** The sheet plays the seconds around the cut with the version and with the normal cut.
   For the loop it plays the end into the start, round and round. It is a composition of its own, so
   nothing in it can reach a Save or an export.
6. **Use.** Nothing plays in the edit until the creator uses a version.

## In the live preview

A version is an ordinary full-screen card that only the compiled preview gets
(`NativeEditorSession.cutEffectCards`). It is never a row of the document, so it has no block on the
timeline and is in no Save. Its frames are worked out from the clips on screen with the server's rules
(`resolve_cut`, `resolve_loop`), and it starts one frame into its file.

It is shown only while all of this holds; otherwise the normal cut or the original end shows:

- the record in the document names it as the active version and is not turned off;
- the server said that this version fits (`can_choose`);
- the two clips beside the join are still as they were when the server said so.

The last one means that after an unsaved trim at the join the plain cut shows until the next Save, also
when the version would still fit.

The faded music of a loop is heard after Save, not in the live preview.

## What can go wrong

| # | What goes wrong | What must happen |
| --- | --- | --- |
| T1 | The switch is off, the server is older, or the edit has no effect and the tab is closed | No new control, and no request while the tab is closed |
| T2 | A newer server adds a state or a field | The version is listed with the server's sentence and cannot be used. The list still opens |
| T3 | Looking, pricing or comparing costs money | Only an approved digest reaches a paid route |
| T4 | The answer to an approval is lost, or the button is tapped twice | The same digest is sent again. No second version is ordered |
| T5 | The idea or the edit changed after the price was shown | The old approval is not sent. The price is asked for again |
| T6 | A version failed or was refused by the check | The reason is told, the cut stays, it cannot be used, and nothing is ordered |
| T7 | A finished version starts to play by itself | It waits until the creator uses it |
| T8 | An edit made by hand is not stored when a route is called | It is stored first and stays. If that fails, nothing is sent |
| T9 | The preview covers other frames than the export, or doubles the picture at a join | The frames are the server's: the frame before and the frame after stay visible, and a loop never shows frame 0 twice |
| T10 | The preview shows a version over a cut it was not made for | The normal cut shows |
| T11 | A version is baked into the document, the timeline or a Save | The document is the same before and after |
| T12 | The checks stop with a version still being made | The panel says so and offers to check again, which buys nothing |
| T13 | An old answer arrives after another video was opened | It is dropped |
| T14 | The opening already closes the loop | It says so and offers nothing for sale |
| T15 | A reorder puts another clip first or last | The original end shows, and the loop can be moved there with its versions |
| T16 | The largest text, German, Turkish or VoiceOver hides an action | Every control has a name and is reachable |
| T17 | The idea holds a line break, a joined emoji or more than the server takes, and the price request is refused | The field turns a line break into a space, drops what the server refuses and stops at 160 code points |

Tests: `CutEffectTests.swift` (requests, order of things, frames), `CutEffectWireTests.swift`
(one whole order of each, against answers recorded from the real routes), `CutEffectRenderTests.swift` (the
compiled preview, exported and read back) and `CutEffectUITests.swift` (the screens, against
`CutEffectUITestFixture`).
