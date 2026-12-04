# KRI-1753: editor preview echo

An iPhone spatial recording has two audio tracks (stereo AAC and 4-channel APAC).
The editor's source conversion mixed both into its working copy. Export reads the first only.

## Real recording, converted on a Mac (2026-12-04)

Share of the converted audio that one time-shifted copy of a clean reference cannot explain,
median over 179 windows:

| Converter | Share unexplained | Second copy |
| --- | --- | --- |
| Before | 0.2874 | 41.8 ms behind, explains the remainder |
| After | 0.0002 | none |

The recording and its audio are private and not in the repository.

## Synthetic two-track source (`NativeVP9SourceTests`)

Before the fix:

```
testProxyKeepsOnlyThePrimaryAudioTrack : XCTAssertLessThan failed: ("0.17948106731662758") is not less than ("0.0017966291284858065") - the second source track was mixed into the editing copy
Executed 5 tests, with 1 failure
```

After the fix: `Executed 6 tests, with 0 failures`.

## Wrong-track control

With the converter changed to keep the last audio track instead of the first:

```
testProxyKeepsOnlyThePrimaryAudioTrack : XCTAssertGreaterThan failed: ("8.266744865214591e-11") is not greater than ("0.01")
testProxyKeepsOnlyThePrimaryAudioTrack : XCTAssertLessThan failed: ("0.17894034893623684") is not less than ("8.266744865214591e-13")
Executed 6 tests, with 2 failures
```

## Not verified

- The fix has not run on an iPhone.
- The VP9 conversion has the same change but no two-track test.
