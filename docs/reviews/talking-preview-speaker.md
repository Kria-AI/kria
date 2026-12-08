# Talking draft preview recovery

The affected phone reported `NativeEditorRenderError.missingVideoTrack`. Its AI edit remains the current server draft; the displayed finished video predates that draft.

Read-only production inspection found one bound original speaker and two video entries in the editor source pool. The current published recipe's video track uses only that speaker, with a matching media identity and fingerprint. The legacy variant has no speaker receipt, so the iPhone cannot choose between two videos and builds no preview track. The published recipe includes a video speaker background and speech cuts; a fallback that treats the finished video as the edited result or drops those lanes would be wrong.

The response now derives a one-speaker receipt only for a current published recipe whose single original video asset exactly matches the job's sole source binding. It preserves any existing receipt and does not alter the stored variant. Missing, stale, multi-source, or mismatched evidence cannot authorize a guessed speaker. The existing iPhone understands this receipt; no new app protocol is required.

Production comparisons of the saved recipe's speaker, fingerprint, and pool membership were read-only. The simulator and API tests use fixtures; they do not establish that the original draft previews, saves, or exports correctly on the physical iPhone. Those checks and rollout remain open under KRI-1772.

## Interrupted Save follow-up, 8 December 2026

A later device trace showed that a render was suspended for over four hours. Six preview failures occurred while the render was resuming. The older diagnostics had no job identifier, so the exact source selection for those failures is unknown. The saved recipe had 32 segments from one original speaker and two other video assets. An unpublished recipe was ineligible for the earlier repair.

The status response now accepts a pending, syncing or interrupted recipe only when its job, variant and saved generation match. A published recipe still needs the winning upload attempt. Both paths require the original media identity, SHA-256 digest and byte count. The editor can also pick up a newly available speaker mapping without replacing the draft.

### Failure modes for KRI-1772 (after fix #2)

- A pending render loses its speaker mapping. The API regression reproduced this before the change for all three unpublished phases and now rejects missing and stale generations.
- Background or insert footage is mistaken for the speaker. The editor regression starts with a stale response and checks all 32 segments refer to the original. A title remains present and no commit is sent.
- A missing track leaves only a finished video without a usable action. The simulator failed the Retry assertion before the change. It now passes alongside the no-player, playable fallback and original-file recovery cases.
- A stale or incomplete composition reaches export. The session checks the pending generation, unsaved changes, retained frame and missing preview media. Preview omissions remain in the draft.

### Local evidence

The focused API, speaker-background, Save and capability parity selection passed 185 tests. The simulator passed 166 native cases and four recovery UI cases. The separate caption approval and Save UI journey also passed. A separately signed fixture app on an iPhone 13 Pro passed all 166 selected tests, including interrupted Save, clean reopen, title editing and Save, inserted clips, backgrounds and playable export. The broader simulator run then found that an offline retry delayed the fallback. The revised editor waits for reconnection or a fresh draft in that case.

The fixture uses short generated cuts and bundled videos. These checks do not establish that the original production edit looks and sounds correct. Reopen it after rollout, compare the speaker, cuts, background, inserted footage and captions, then edit, save, reopen and inspect the exported movie. No production changes were made.
