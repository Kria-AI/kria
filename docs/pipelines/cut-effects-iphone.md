# Generated transitions and the loop on the iPhone (KRI-1830, KRI-1831)

The editor's side of the `/plan-items/{item_id}/transitions` and `/plan-items/{item_id}/loop` routes.
The routes, the prices, the checks of a version and the frames it covers belong to the server.

The creator never fills in a form. Kria looks at the shots and offers finished ideas, or takes one prompt
in the creator's own words ([how the ideas are written](transitions.md#ideas)).

## Where it is

Two places show the same ideas (`CutEffectPanel.swift`):

- **Transition ideas** in the Visuals panel looks at the whole video: a library of up to six ideas, each
  with its place in the video.
- **The clip panel's Transition tab** is about one join. A clip with a clip after it asks about that cut.
  The last clip asks about the loop, the way from that clip back to the first.

`CutEffectCoordinator` holds what the routes answered. It asks them when a page opens, or when the
edit already has an effect on a cut or a loop. Any other edit sends no request. When the server says
the feature is off, the tab looks as it did before.

## The order of things

1. **Ideas.** They load by themselves when the page opens. A look costs the creator nothing and is kept, so
   opening the page again does not look again. "Other ideas" asks for different ones. A join that is
   better as a normal cut says so.
2. **Or one prompt.** One field, "Or describe your own idea". Anything from a few words to a whole prompt
   comes back as an idea with a price.
3. **Make.** "Make it for about $X" on a card is the only purchase. It places the effect and orders one
   version. The normal cut plays until a version is used.
4. **Compare.** The sheet plays the seconds around the cut with the version and with the normal cut.
   For the loop it plays the end into the start, round and round. It is a composition of its own, so
   nothing in it can reach a Save or an export.
5. **Use.** Nothing plays in the edit until the creator uses a version.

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
| T3 | Looking, asking for other ideas, typing or comparing buys a clip | Only the button that shows a price reaches the route that buys |
| T4 | The answer to a purchase is lost, or the button is tapped twice | The same tap is sent again. No second version is ordered |
| T5 | The price or the shots changed after the idea was shown | Nothing is placed or bought. The creator is told and gets new ideas |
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
| T17 | The typed prompt holds a line break, a joined emoji or more than the server takes | The field turns a line break into a space, drops what the server refuses and stops at the limit |
| T18 | One typed prompt is not enough, and the creator is asked for more fields | It comes back as an idea with a price, also when the ideas model is off or down |

Tests: `CutEffectTests.swift` (requests, order of things, frames), `CutEffectWireTests.swift`
(one whole order of each, against answers recorded from the real routes), `CutEffectRenderTests.swift` (the
compiled preview, exported and read back) and `CutEffectUITests.swift` (the screens, against
`CutEffectUITestFixture`).
