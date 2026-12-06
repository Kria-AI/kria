# Talking draft visual preview evidence

The creator's AI edit should preview and save with its added visual, without
replacing the edit with the last finished video. Production read-only inspection
found a current owned draft visual, a matching ready project asset and an existing
storage object; the finished variant had no visual block, so its timeline omitted
the draft visual. No media or private paths are included here.

The integration case exercises the timeline read against PostgreSQL with an owned
draft-only visual. It also checks stale generation, wrong draft owner and a forged
path. This establishes the missing API source projection only; an actual iPhone
preview, saved export and production rollout remain unverified under KRI-1772.

Failure modes for KRI-1772 (after fix #2)
- Current draft has a visual absent from the finished variant -> timeline includes its source | covered by tests/integration/test_staged_visual_preview.py::test_current_draft_visual_is_available_to_the_native_preview
- Draft belongs to another owner or an older generation -> no draft source is returned | covered by tests/integration/test_staged_visual_preview.py::test_current_draft_visual_is_available_to_the_native_preview
- Draft names a different storage path from its owned asset -> no source is returned | covered by tests/integration/test_staged_visual_preview.py::test_current_draft_visual_is_available_to_the_native_preview

Remaining evidence gaps: actual iPhone loading, preview fidelity, save and export;
source expiry, changed storage generation, conflicting visual IDs and media masked
during a rerender need end-to-end coverage. KRI-1772 remains open until the real
edit is verified after rollout.
