# Landscape intro picker verification

The first render uses the chosen title rows on the approved output canvas. The chooser uses the montage's predicted canvas and the actual native text renderer. The first render fits the rows again, measures the sampled faces and overlapping text, and chooses or outlines ink against the opening frames.

![The native chooser and export frames for English and Turkish, landscape and portrait](native-preview-export.png)

The source plate is synthetic. Its red top and bottom edges are outside the 16:9 crop and remain inside the 9:16 crop. The native export test also renders the landscape chooser over a white plate to check the contrasting outline.

| Output | Codec | Size | Duration |
| --- | --- | --- | --- |
| Landscape English | H.264 | 1920 × 1080 | 4 s |
| Landscape Turkish | H.264 | 1920 × 1080 | 4 s |
| Portrait English | H.264 | 1080 × 1920 | 4 s |
| Portrait Turkish | H.264 | 1080 × 1920 | 4 s |

Run from the native media-engine package:

```sh
KRIA_LANDSCAPE_INTRO_NATIVE_EVIDENCE_DIR=/tmp/intro-evidence \
  swift test --filter LandscapeIntroPickerExportTests
```

The checked-in synthetic title layers came from the real chat, dispatch and guided writer test. The native export uses those layers with a synthetic media asset, rather than exporting the whole original montage recipe. No creator media is used.

The backend gate, PostgreSQL dispatch, route-specific workers and layout preflight were verified by the focused intro regression suite. The separate iPhone UI test exercises the chooser card and selection receipt using the server-generated fixture. This is not a production or physical-device test.
