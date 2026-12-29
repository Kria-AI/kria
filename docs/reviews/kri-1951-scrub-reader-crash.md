# KRI-1951: the app closed itself while a chat was open

Issue: [KRI-1951](https://linear.app/kria/issue/KRI-1951). iPhone 14 (iPhone14,7), iOS 27.2.1, TestFlight 2281, Low
Power Mode, in the foreground, 89 minutes after launch, 2026-12-28 11:09:27 UTC.

## What the crash report says

- `EXC_BAD_ACCESS`, `KERN_INVALID_ADDRESS at 0x10`, in `-[AVAssetReader startReading] + 500`, on the queue
  `kria.scrub-frame-reader`. That queue belongs to `ScrubFrameReader` (KRI-1788): it reads the frames around the paused
  picture in order, so a drag finds them ready.
- At the same moment another thread was handling the end of a connection to the phone's media service
  (`__figXPCConnection_HandleConnectionDemise`, `AVFigRouteDiscovererRouteServerDied`).
- A chat was on screen, not the Editor.
- The three Kria frames above `startReading()` are named from the source, not from the build's dSYM. Only one place in
  the app runs on that queue, and only one line there starts a reader. The file is the same in build 2281
  (`cc1af2dec`) and on `main` before this fix:

  | Frame | Image offset | Code in `ScrubFrameReader.swift` |
  | --- | --- | --- |
  | 1 | `0x1486814` | `run(_:token:deliver:)`, line 87, `reader.startReading()` |
  | 2 | `0x1486334` | the block in `read(_:deliver:)`, lines 46 to 47, which calls `run` |
  | 3 | `0x7d0c38` | Swift's shared thunk that lets libdispatch call that block |

  The dSYM (`9c3ba3ff-8283-3fcb-9b34-a4f16c00d0b8`) was made on GitHub's release runner and not kept there; the workflow
  saves no artifact. A rebuild on the developer's Mac would not match, because it has Xcode 26.6 and the runner used
  26.3. App Store Connect may hold the symbols: with a team account, Xcode's Organizer then names the frames of this
  crash.

## Cause

1. **The address.** `startReading()` asks AVFCore's internal reader for its function table. When the `AVAssetReader` is
   emptied while it starts (it moved to failed, cancelled or finished), that internal reader is null and the lookup reads
   address `0x10`. Seen in the disassembly of iOS 26.5's AVFCore and reproduced on macOS 26 with the program below: a
   composition reader emptied inside `startReading()` crashes at `0x10` every time (3 of 3), one call below
   `startReading()`; on the phone it was `startReading()` itself. The app only ever touches a reader on its own queue, so
   here it was not the app that emptied it. The media service dying at that moment is the best-supported reason; it
   cannot be reproduced on a simulator, which has no separate media service.
2. **Why a reader was starting at all.** The chat prepares its Editor behind itself. When that hidden Editor's paused
   still was drawn, it read up to 36 frames around it, in chunks of 15, each chunk with a new `AVAssetReader`. The same
   happened after every rebuild, including the one the app makes when the media service comes back. Nobody can drag a
   hidden Editor, so those reads were of no use.
3. **Nothing stopped them.** The app listened only for the service coming back (`mediaServicesWereReset`), not for it
   going away, and a read that failed planned the next one at once: a new reader while the service was still down.

An access violation inside AVFCore cannot be caught, so the fix is about when a reader is started. It lowers the risk of
this crash. It does not prove that Apple's race is gone.

## Fix

- Frames around a paused picture are read only for an Editor on screen. The read starts as the Editor opens and ends when
  it closes. A drag reads as before.
- Every loss and every reset of the media service starts a new generation (`MediaServices`), counted on the thread that
  posts the notification. A `ScrubFrameReader` belongs to the generation it was made in, and a live preview to the one
  its build began in. Once that generation is over, or while the service is away, no `AVAssetReader` is made or started
  for them, a running read ends, and a frame already decoded is dropped on the main thread instead of shown. This also
  holds when the service goes away and comes back before anyone looked. The reader checks on its own queue, before it
  makes the `AVAssetReader` and again right before `startReading()`.
- A reader that already failed is not started: `startReading()` throws an Objective-C exception then, which also closes
  the app.
- A read that brought no new frame does not plan the next one. Before, a failing read started new readers without a
  pause until the loss was announced. The next seek or finger movement asks again.
- After the service is back, only the rebuilt preview is read. A live preview from an older generation is rebuilt, never
  updated in place (KRI-1771 rebuilds it from the reset handler; this holds for every other way an edit can reach it).
- The loss is written to the preview diagnostics (`media-services-lost`), so the next report shows it.

## Ways this can fail (written before the code)

| # | Failure mode | Guard (`ScrubReadMediaServicesTests`) |
| --- | --- | --- |
| 1 | An Editor prepared behind the chat reads frames. | `testAnEditorPreparedBehindTheChatReadsFramesOnlyOnceItOpens` |
| 2 | The frames are never read once it opens, so the first drag is slow again. | same test; `TimelineScrubFollowTests` |
| 3 | Leaving the Editor leaves its read running. | `testLeavingTheEditorEndsItsRead` |
| 4 | The service goes away during a read, which then starts the next reader. | `testALostMediaServiceEndsTheReadAndNoneStartsUntilItIsBack` |
| 5 | A seek or a drag starts a reader while the service is away. | same test |
| 6 | A read already queued starts although the loss was announced. | `testAReaderFromBeforeTheLossNeverStartsAgain` |
| 7 | Reading stays off after the service is back. | tests of 4, 6, 10 and 15 |
| 8 | A read fails before the loss is announced and is started again at once, over and over. | `testAFailedReadIsNotStartedAgainByItself` |
| 9 | After the service is back the preview no longer plays, or a drag no longer follows the finger. | `testPlaybackAndDraggingWorkOnceTheServiceIsBack` |
| 10 | The service goes away and comes back before the reader's queue looks: a read asked for before that starts anyway. | `testAReaderFromBeforeTheLossNeverStartsAgain`, `testAQuickLossAndResetLeavesTheOldPreviewUnread` |
| 11 | A frame decoded before the loss waits for the main thread and lands after the reset. | `testFramesDecodedBeforeTheLossNeverArriveAfterTheReset` |
| 12 | A reader object is made while the service is away. | `testAReaderFromBeforeTheLossNeverStartsAgain` |
| 13 | Between the reset and the rebuilt preview a drag reads the old composition. | `testAQuickLossAndResetLeavesTheOldPreviewUnread` |
| 14 | Only the reset is announced, not the loss, and 10 or 11 happens. | `testFramesDecodedBeforeTheLossNeverArriveAfterTheReset` |
| 15 | A preview whose build began before the loss is installed after the reset and read as if it were new. | `testAPreviewBuiltAcrossALossIsNotRead` |

Results on an iOS 26.5 simulator:

- 1 to 8 (2026-12-28): the tests fail with the guards switched off and pass with them. Without the guard for number 8, a
  clip that can no longer be read started 41 readers in one second; with it, at most 3.
- 10 to 15 (2026-12-29): with a check that only asks whether the service is running, the four tests for these fail and
  the other five pass. The old reader then delivers all its frames after the reset, and all 30 decoded frames land.
- Without the rule that an older preview is rebuilt, the tests of 4, 9, 13 and 15 fail: the updated preview is never
  read ahead again.
- With the fix all 9 tests pass, five times in a row. 147 more classes that touch the Editor, the preview, playback or
  the audio session pass too: 2,499 tests, 0 failures, 28 skipped. All of these ran on one build that also holds #2934,
  #2916 and #2948, which change the same editor file.

Number 9 guards against a regression; it is about behaviour the fix must not change.

## Not covered

- The service dying in the few milliseconds of a `startReading()` call in an open Editor, before the system has told the
  app. That call is Apple's and cannot be guarded; the change removes the calls nobody needed and the ones made after the
  loss was announced.
- Why the phone's media service went away. The crash report does not say.
- Other places that use `AVAssetReader` (scrub copies, sound waveforms, exports). They run on demand, not in the
  background of a chat, and no crash was reported there.
- The crash was not reproduced on an iPhone.

## Reproducing the address

`xcrun swiftc -O empty.swift -o empty && ./empty clip.mp4` on a Mac prints the crash (exit 139). It empties the reader
from its own status change, inside `startReading()`.

```swift
import AVFoundation

final class Emptier: NSObject, @unchecked Sendable {
    override func observeValue(forKeyPath: String?, of object: Any?, change: [NSKeyValueChangeKey: Any]?,
                               context: UnsafeMutableRawPointer?) {
        if let reader = object as? AVAssetReader, reader.status == .reading { reader.cancelReading() }
    }
}

func start(_ path: String) async throws {
    let asset = AVURLAsset(url: URL(fileURLWithPath: path))
    let track = try await asset.loadTracks(withMediaType: .video)[0]
    let edit = AVMutableComposition()
    let copy = edit.addMutableTrack(withMediaType: .video, preferredTrackID: 1)!
    try copy.insertTimeRange(CMTimeRange(start: .zero, duration: CMTime(value: 2, timescale: 1)), of: track, at: .zero)
    let reader = try AVAssetReader(asset: edit)
    let output = AVAssetReaderVideoCompositionOutput(videoTracks: [copy],
        videoSettings: [kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32BGRA])
    output.videoComposition = try await AVMutableVideoComposition.videoComposition(withPropertiesOf: edit)
    reader.add(output)
    let emptier = Emptier()
    reader.addObserver(emptier, forKeyPath: "status", options: [], context: nil)
    print(reader.startReading(), asset) // EXC_BAD_ACCESS at 0x10
}

try await start(CommandLine.arguments[1])
```
