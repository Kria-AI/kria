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

These rows compare equal as values on the captured Mac. Before the change, raw JSON hashes differed. The saved-intro choice checks the whole-row digest before fitting or staging the requested style, and a numerically identical row thus failed the stale-card check. The editor operation compiler independently uses that digest too.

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

The test goes through persisted submit-turn, wording approval, the fitted Serif + italic card, and an editor-state-bearing choice. It uses the captured native request envelope and derives the rows for both taps from the fresh persisted head, transforming only integral JSON numeric spellings. It asserts semantic equality and different serialized numeric spellings before submitting each choice, then asserts both saved looks match their selected previews, preserve the approved synthetic words, leave the current job and plan unchanged, and never enqueue a render. Separate variants change the native words, position or size by one pixel: the stale offer must be refused and no newer draft created. The existing generation-change control also remains.

### CI portability correction

The [initial hosted API shard](https://github.com/Kria-AI/kria/actions/runs/46602657394/job/142488607556) failed three cases before the choice submission: the runner fitted the same words to 116.0 px, while the Mac fixture captured 117 px. Those values really differ and should never be treated as equivalent. An isolated Linux title-fit probe reproduced the CI value exactly. This correction leaves the runtime digest unchanged and uses the persisted fit on both platforms; the one-pixel negative case explicitly verifies that a real size mismatch still rejects.

The initial hosted shard had 3 fixture-setup failures. The corrected branch was tested with:
- Local Linux (Python 3.11, local `nova-kri37-ci-tools:local` image, disposable PostgreSQL 16/Redis 7 matching the CI service tags, locked pytest-timeout 2.4.0, no external network): running the original test against the original fixed backend reproduced the hosted failure at its equality assertion (1 failed); the revised six-case test passed (6 passed in 7.79s). The fitting probe independently produced 116.0 px. This is a local Linux approximation, not the identical hosted runner image or architecture.
- Local Mac: **338 passed** in 61.32s, including intro planning/postgres routes, editor-state turns, wording journeys, fitting, and EN/TR copy catalog guards. A local Redis checkpoint-discard warning in the original replay did not prevent it from entering the saved-editor path.
- Hosted [CI attempt 4](https://github.com/Kria-AI/kria/actions/runs/46617855756/attempts/4) passed on `e597dd9f48d458e7ada6e093473540248e8662c9` before main advanced.

## Main integration

Current main at `e11be03a4ed468705eefdc62f540dcd413b2d851` added the saved native preview capture hook in #2614. The merge preserves the documented `[new-title]` capture, its three-draft sequence and the new native-state case matrix; other cases cannot overwrite that capture. The runtime numeric canonicalization and real size/word/position and generation refusals are unchanged.

Retested the merged source:
- **361 passed** on Mac with the two selected journeys' complete API test set, adjacent editor-state, fitting and copy catalog guards. Enabling `KRI1660_SAVED_INTRO_FIXTURE_OUT` across the suite emitted precisely three editor drafts (plain, `grotesk_loop`, `script_serif`), independently verifying main's capture workflow.
- **3 mapped iPhone tests passed** on the disposable iOS 26.5 iPhone 17 Pro simulator: `SavedIntroPreviewTests.testSavedChatIntroDraftChangesTheActualPausedAndPlayingPreview`, `IntroLookAskUITests.testALandscapeMontageLookIsDrawnOverHerClipAndSendsItsKey`, and `IntroLookAskUITests.testAMontageLookIsDrawnOverHerClipAndSendsItsKey`.
- New hosted CI must be evaluated against the merge head separately.

No production footage or private source data was used. Local runtime was replayed offline without model calls. This establishes the numeric representation failure and a local save-path fix, not a production-device replay or proof of the separate playback symptom. An open card minted by the pre-fix digest may require a fresh style offer after a backend deployment. No deployment or merge is included; the refusal fix is API-only, so it does not require a new iOS build.
