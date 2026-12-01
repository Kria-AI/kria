# KRI-1685: iPhone chat composer growth

The creator reported that long dictation did not fit in Kria chat on November 30, 2026. They asked for the field to grow as they type or dictate. At the default text size in portrait the field should show more than four lines, keep the rest available by scrolling, leave Send and the mic reachable, and return to its original height after Send. A shorter final transcript should replace the live draft and resize the field again.

The production entry point is the new-project chat. The existing fixture transport scripts the microphone and final transcription. The native chat, microphone controls, composer, keyboard, and Send action are real. These tests do not send creator data or call a model.

## Replay

Use a disposable iPhone 17 simulator running iOS 26.5. Build and run the named tests with:

```sh
bash scripts/ios/generate-project.sh
xcodebuild -project src/apps/ios/Kria.xcodeproj -scheme Kria \
  -destination 'platform=iOS Simulator,name=iPhone 17,OS=26.5' \
  -parallel-testing-enabled NO \
  -only-testing:KriaUITests/CreationUITests/testChatComposerGrowsForTypedTextAndResetsAfterSending \
  -only-testing:KriaUITests/CreationUITests/testChatComposerGrowsForLiveDictationAndRefitsFinalText \
  -only-testing:KriaUITests/CreationUITests/testDictationShowsLiveWordsThenServerTextAndIsSendable \
  CODE_SIGNING_ALLOWED=NO test
```

On the baseline, a fourteen-line partial and a five-line final transcript both occupied 72.67 points. The live test failed because it had no scrollable transcript and the shorter replacement did not shrink the field. The baseline typed smoke passed its growth check, which accepted the existing four-line cap; the final regression rejects that cap at the tested text size. No production job exists for the composer layout.

All three tests passed with the fix. The long typed draft grew beyond four lines and kept Send reachable above the keyboard. The live transcript filled six lines, started at the end, and let the tester scroll to earlier words without opening the keyboard. The shorter final transcript resized the field, and Send cleared it. The existing short dictation path also passed.

[Live tail](kri-1685/live-tail.png) shows lines 9 through 14. [After scrolling up](kri-1685/earlier-words.png) shows lines 1 through 6. Both screenshots are composer crops from the same synthetic run.

This verifies the native simulator UI with fixture speech. It does not verify microphone recognition on a physical device, language selection, or TestFlight rollout.
