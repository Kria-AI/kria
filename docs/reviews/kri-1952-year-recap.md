# KRI-1952 · Year Recap verification

## Acceptance

Create an editable recap of a year in Photos. An optional selection limits what can be used. When a still can share a layout with other shots in the same month, it should stay in the edit without becoming a standalone slide. Do not associate it with a different named event. Preserve clip identity, movie trim points and event titles through a save, reopen and export.

## Original failure and negative control

In the original iPhone edit a still occupied 22.27–23.63 seconds by itself. A check of the saved timeline grouped slots by split section, treated ungrouped clips individually and rejected any section containing only one photo. It rejected five holds, including a month opener which lacked the single-print presentation flag. A check of that flag alone would have missed the opener.

## Reproduction on synthetic media

Use an empty, booted iOS simulator named `Kria Recap QA`, install the Debug app, then run `python3 scripts/ios/seed-year-recap.py` once. The seeded tests require full Photos access for the test app. Run from the repository root.

```sh
xcodebuild test -project src/apps/ios/Kria.xcodeproj -scheme Kria \
  -destination 'platform=iOS Simulator,name=Kria Recap QA' \
  -parallel-testing-enabled NO \
  -only-testing:KriaTests/YearRecapJourneyTests \
  -only-testing:KriaTests/NativeSplitScreenTests/testDelayedFirstPanelKeepsTheOtherPanelsExactStart
```

Ten seeded tests passed. The run exercised missing media, wrong-month and wrong-title controls, manual source restrictions, scoped revisions, editor changes, undo and redo, reopening and native movie export. The missing-source case retained 11 distinct slots from 12 inputs and checked the original movie peak and the association between title and movie. The adjacent equal-width and delayed-playback cases checked that grouped footage retains its timing and geometry.

## Native export

A private simulator replay used the original 165 selections and the same named events. It passed source-set equality, month membership, section validity, save and reopen, and export duration checks. The affected shot appeared in a six-item montage before the moving footage at 22 seconds. The same section-level check rejected five original holds and found zero in the revised timeline. All nine titles stayed in their original months.

The native movie decoded fully with FFmpeg in error-stop mode. FFprobe reported 1,510 frames at 30 fps, 1080 × 1920, 50.33 seconds including the branded ending. Frame samples around the reported cut and the single-photo month opener showed the intended groups. Short staggered entrances are intentional. If an eligible companion does not exist, the builder keeps the memory in its own month.

No private media, project data, local identifiers or raw device logs are included. This comparison isolates layout on the same selections. It does not measure the time required to scan a new library.

## API and rollout scope

The 71 focused offline API checks passed. They cover stored multilingual model replies, scoped changes, submit/retry on scratch PostgreSQL, event citations, creation direction, language handling and runtime routes. No paid model calls were needed for this correction. A production generation job does not exist for the native layout issue. The iPhone distribution build and production rollout are separate from these checks. The optional chat and research flags default off.
