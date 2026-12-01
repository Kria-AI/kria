# Saved intro choice after the native editor round trip (KRI-1660)

## Request and boundary

The creator approved the opening-title wording on an existing Talk to Camera video, then selected the offered **Serif + italic** preview. The coordinating session's read-only incident trace identifies two separate turns on 2026-12-01 UTC: wording approval at 07:22:15, successful draft apply at 07:22:20, and the style choice at 07:22:27. The second turn displayed "I couldn't apply that edit, so your video is unchanged." The first had already saved the title. No server render was requested. A separate native playback investigation is outside this change.

Expected: the selected style changes the saved editable title, retaining its exact approved words, the existing job and generation, and the other editor lanes. Old cards must still be declined when the saved title or render baseline really changed.

## Reproduction

Synthetic title and video, with the actual native editor-state JSON emitted by the iPhone simulator's editor after staging the approved title. The fixture [native state](../../src/apps/api/tests/fixtures/kri1660_native_title_state.json) substitutes only the synthetic client state ID. The backend persists the ordinary title with floating-point timing and size, whereas Swift's JSONEncoder emits the same integral doubles as JSON integers.

| Field | Persisted JSON | Native client JSON |
| --- | --- | --- |
| start_s | 0.0 | 0 |
| end_s | 3.0 | 3 |
| size_px | 117.0 | 117 |

The rows compare equal as values. Before the change, raw JSON hashes differed. The saved-intro choice checks the whole-row digest before fitting or staging the requested style, and a numerically identical row thus failed the stale-card check. The editor operation compiler independently uses that digest too.

The fix canonicalizes integral numeric values for both digest producers. It does not ignore a field, round nonintegral values, alter the approved words, relax generation/variant/job identity, or bypass verification of the offered fitted preview.

## Local replay

From an isolated PostgreSQL test database, run:

```sh
bash scripts/check-api.sh test \
  'tests/kria/test_kri1660_intro_look_e2e_postgres.py::test_existing_portrait_talking_chat_picks_stage_exact_preview_rows_twice' \
  -q --tb=short
```

The original implementation fails the native-roundtrip case with the exact reported reply:

```text
AssertionError: I couldn't apply that edit, so your video is unchanged.
assert [] == ['draft.apply_editor_ops']
```

The test goes through persisted submit-turn, wording approval, the fitted Serif + italic card, and an actual editor-state-bearing choice. It then requests and selects a different look, carrying the latest revision with the same numeric encoding behavior. It asserts both saved look rows match their selected previews, preserve the approved synthetic words, leave the current job and plan unchanged, and never enqueue a render. Separate variants change the native words or position: the stale offer must be refused and no newer draft created. The existing generation-change control also remains.

Focused verification on the fixed branch: **337 passed** in 69.95s, including the intro style planning/postgres routes, editor-state turns, wording journeys, fitting, and EN/TR copy catalog guards. The exact five-case persisted style journey passed. A local Redis checkpoint-discard warning did not prevent the offline replay from entering the saved-editor path.

No production footage or private source data was used. Local runtime was replayed offline without model calls. This establishes the numeric representation failure and a local save-path fix, not a production-device replay or proof of the separate playback symptom. An open card minted by the pre-fix digest may require a fresh style offer after a backend deployment. No deployment or merge is included; the refusal fix is API-only, so it does not require a new iOS build.
