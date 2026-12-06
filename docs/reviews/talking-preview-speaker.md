# Talking draft preview recovery

The affected phone reported `NativeEditorRenderError.missingVideoTrack`. Its AI edit remains the current server draft; the displayed finished video predates that draft.

Read-only production inspection found one bound original speaker and two video entries in the editor source pool. The current published recipe's video track uses only that speaker, with a matching media identity and fingerprint. The legacy variant has no speaker receipt, so the iPhone cannot choose between two videos and builds no preview track. The published recipe includes a video speaker background and speech cuts; a fallback that treats the finished video as the edited result or drops those lanes would be wrong.

The response now derives a one-speaker receipt only for a current published recipe whose single original video asset exactly matches the job's sole source binding. It preserves any existing receipt and does not alter the stored variant. Missing, stale, multi-source, or mismatched evidence cannot authorize a guessed speaker. The existing iPhone understands this receipt; no new app protocol is required.

Production comparisons of the saved recipe's speaker, fingerprint, and pool membership were read-only. The simulator and API tests use fixtures; they do not establish that the original draft previews, saves, or exports correctly on the physical iPhone. Those checks and rollout remain open under KRI-1772.
