# Year Recap chat verification

## Request and acceptance

KRI-1952 covers editable, account-local Year Recaps. Creators need the ordinary Kria conversation inside the editor on new and saved cuts, including drafts created before chat was linked. Production must use the hosted service without a companion computer. Applying an instruction must preserve untouched shots, split layouts, styles and timing. A compound request must not silently produce just the easy part. Clarification or an unsupported request leaves the cut unchanged.

## Observations

The original drawer path constructed a standalone editor. The saved-row UI check failed to find the conversation button before the routing change. With the shared editor, the seeded iPhone simulator test created a recap from the drawer, reopened the saved row, requested a title, applied the proposal and saved it. A second open showed both the title and the original message. The normal video type, optional selection and Photos insertion paths also passed. Tests use the simulator-only recorded transport.

A separate signed development build on a physical iPhone sent one masked title rename through the real Edit Copilot (Gemini 3.1 Pro preview). The successful worker turn took 8.03 seconds. The first title changed, other titles, clip order, geometry and styling were unchanged, undo and redo worked, and the new title survived saving and reopening. The temporary copy was removed. No original titles or media went to the provider. The settled charge was USD 0.089768. Two earlier connection timeouts retained USD 0.971460 of reservations with unknown final billing. Only the temporary development worker used IPv4 routing. This test preceded the compound transition fix and establishes development behavior only.

Two additional negative controls failed before correction. A title and crossfade request lost its crossfade. A title combined with a scene action offered a partial proposal. The API tests now check both operations survive together, a scene action prevents the partial proposal, and a clarification returns no edit. The scratch database tests exercise the real turn claim, reply and retry boundaries with recorded provider transport. They also reject an unrelated event name.

## Reproduction and limits

Use the seeded simulator and test commands in [the runbook](../runbooks/year-recap.md). Run the API checks against a migrated scratch database with recorded responses. The simulator gallery and provider transport are synthetic. Production and TestFlight verification require the release workflows. Existing drafts remain local to their signed-in account and app container. Direct timeline edits and requests that rebuild from Photos use different review paths. An older draft without source links cannot reconstruct missing originals. No arbitrary request or account-wide success is assumed from these samples.
