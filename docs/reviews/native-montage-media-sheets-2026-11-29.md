# iPhone montage media sheets, November 29, 2026

## What changed

1. **Add Footage:** The baseline had two Upload tiles, separate footage and photo lists, and a reuse message. The new sheet has one Upload tile. The Photos gallery confirms one numbered mixed selection. The sheet lists added videos and photos in pick order on this iPhone.
2. **Songs:** The baseline used a photo icon for song upload and repeated the rights notice. The new empty state uses a music note and one notice. The attached state shows the song and its filming range without a disabled copy of the Upload tile.
3. **Overlays:** The baseline repeated what to add in several lines. The new sheet shows Upload and Generate with a short upload disclosure. Preparation, retry, and removal remain available.

The shared Back button has a localized label, a 44-point target, and more space below the sheet's rounded top.

## Simulator evidence

An account-free fixture opened the actual native creation sheet from the composer. The before capture covered all three steps. The updated tests checked the following on an iPhone 17 Pro simulator running iOS 26.5:

- `AttachmentFlowUITests/testMixedMontageFootageConfirmsOnceAndKeepsSuccessfulPicksInOrder`: Cancel attached nothing; numbered photo and video picks confirmed together; one extra video hit its capacity limit; a failed photo did not drop the successful picks. The attached photo appeared above the video in selection order and remained after navigating away and back.
- `AttachmentFlowUITests/testMontageMediaSheetScreens` and `testMontageSongUploadOpensAudioSources`: Back worked, all three screens were captured, and the empty song step offered Files but not Photos.
- `SongRangeUITests/testSettingARangeShowsItOnTheRowReopensWithItsValuesAndClearsBackToTheWholeSong`, `SongOrderUITests/testAddYourSongStepAppearsOnlyWhenTheServerAdvertisesIt`, and `GeneratedMediaUITests/testTwoOverlaysEachWithTheirOwnPromptAreUsedTogether`: The existing audio and overlay actions were exercised separately.
- `NativeInstantAddTests/testOrderedMixedBatchKeepsSuccessfulPicksAndSavesInSelectionOrder`: The separate native editor timeline append round-trip still saved its successful mixed picks in order.

The numbered screenshot packet and Xcode result bundles contain only fixture data and are separate from the repository. The order shown in Add Footage is device-local; the change does not set the generated montage's final cut order. Physical-device, VoiceOver, large Dynamic Type, iCloud file providers, and signed-in Saved uploads were not verified in this run. No production project, render, or rollout was exercised.

## Review follow-up

- Mixed Add Footage → Saved uploads has a short photo/video empty-state message and keeps the Photos action. A mismatched original still blocks relink and now refers to the original photo or video, not just video. Other Saved uploads screens retain their copy.
- An upload failure with an item row stays on that row, with one Retry action. A failure before an upload row exists still has its own notice.
- Montage does not offer the video camera in the creation stage, composer tray, Add Footage, or its gallery. Talk to Camera retains video recording. Narrated voiceover is unchanged.
