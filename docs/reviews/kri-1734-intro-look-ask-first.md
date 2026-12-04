# Ask the intro look before adding the title (KRI-1734)

## Request and ruling

On a saved Talk to Camera edit the creator typed "Add an opening title", chose "Generate one" and then "Use this wording". The server added the default Playfair Display title at once and attached the intro look question to that draft (the KRI-1660 order, #2601). She then tapped "Bold + marker" (`grotesk_pen`). The reply was "I couldn't apply that edit, so your video is unchanged." and the look was never applied.

The founder ruled that the look is asked first. The title is added only once she has picked: one of the offered looks, or "Just the title".

## Production trace (read-only admin API, 2026-12-01 UTC)

- The approval turn ran on f95543f05f, before #2615. It staged draft revision 1 with the plain title row, whose numbers were floats (`start_s: 0.0`, `end_s: 3.0`, `size_px: 120.0`). The question's `editor_intro.title_rows_digest` (`965293ef…`) equals the raw-float digest of that row. The same row as Swift's `JSONEncoder` writes it (`0`, `3`, `120`) digests to `d4a875df…`.
- The tap turn finished in 1.3 s with outcome `unclassified_recovery`. All five refusals then shared that code.
- The approval's `draft_applied` carries no `editor_state_source`, so that turn carried no editor state. The admin API does not expose a turn's stored `editor_state`, so whether the tap carried one is inferred, not observed. The production flag snapshot (`tests/prod_flags.snapshot.json`) records `kria_editor_state_turns_enabled: true`.

## Offline replay of the production order

The KRI-1734 test journey ran in this worktree after the outcome codes landed and before the ask-first change: authorship, generated wording, approval (title staged, question attached), then the `grotesk_pen` tap. It used real PostgreSQL and the real runtime, with the model answers replayed. The phone's editor state is modelled from `Core/Services.swift` (`JSONValue` numbers are Doubles, whole ones written as integers) and `NativeEditorDocument.encodeText` (the decoded row plus `id`, `text`, `start_s`, `end_s`, and `role`, null when absent). `rows_digest` was swapped for the f95543f05f form for the "prod digest" rows.

| Digest | Editor state on the tap | Tap result | Outcome |
| --- | --- | --- | --- |
| prod (raw JSON) | none | `draft_applied` | none |
| prod (raw JSON) | phone, plain title staged | "I couldn't apply that edit…" | `recovery / editor_intro_stale_pin` |
| main (#2615 canonical) | none | `draft_applied` | none |
| main (#2615 canonical) | phone, plain title staged | `draft_applied` | none |

The no-state tap applies on prod code, so the failing production tap most likely carried the phone's state. With that state, the only refusal that fires is the stale pin. #2615 (merged 2026-12-01 15:01 UTC, after f95543f05f was built) already canonicalises integral numbers in `rows_digest` for both the question pin and the editor op. Main needs no further digest change.

## Change

1. Each refusal of a saved-editor intro look records its own outcome code: `editor_intro_no_target`, `editor_intro_unsupported`, `editor_intro_title_rows_invalid`, `editor_intro_stale_pin`, `editor_intro_offer_unavailable`, `editor_intro_option_changed`, `editor_intro_already_current` and `editor_intro_too_few_looks`. The planner fallthrough records `editor_intro_copy_pending` or `editor_intro_not_admitted`. The creator's reply text is unchanged.
2. Approving the wording on a saved Talking edit without a title now returns only the look question. Nothing is staged. The question carries the approved plain row (`approved_title_rows`) and the pin of the video as it is (no title rows). It offers every fitted look plus "Just the title".
3. A look tap stages two `apply_saved_intro_style` ops in one draft: the plain row on the empty pin, then the look pinned over that row. "Just the title" stages only the plain row. The op compiler is unchanged, so each op keeps its own guard. A title she added in the meantime, a newer render, or a changed offer still refuses the tap.
4. With no look to offer, approval stages the plain title, as before.

## Verification

`tests/kria/test_kri1660_intro_look_e2e_postgres.py::test_approved_wording_asks_the_look_before_the_title_is_added` covers `grotesk_pen` and "Just the title", each with and without the phone's editor state. It then restyles through the phone's state. It failed on main at the approval turn (`draft_applied` instead of the question) and passes with the change. The KRI-1660 journey's new-title and native cases now expect the question first. Their stale-card refusals assert `editor_intro_stale_pin`, or `editor_intro_title_rows_invalid` after a newer render drops a chat-added title.

## Gaps

- No device replay. The iPhone parses and draws `intro_look` questions on any assistant event (`ChoiceQuestion.parse`, `DesignPreviewStrip.tileAnswers`), so no iOS change is expected. This is not verified on a device.
- The approval turn is now stamped `blocked / unresolved_choice:intro_look`, like "Try intro styles". Before, it was a delivered draft.
- The tap's `draft_applied` says "Updated the opening title." It carries no title requirement receipt, which the old approval draft did ("Done: an opening title (…)").
- The checked-in iOS fixture `KRI1660SavedIntroEditor.json` holds three drafts (plain, then two looks). Recapturing it from the new-title journey now yields two drafts, because the first tap adds the title in its look.
