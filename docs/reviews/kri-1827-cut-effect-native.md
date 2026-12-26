# KRI-1827: frames and sound of an effect on a cut

Run on 2026-12-25. The phone's own exporter (`AVFoundationLocalExporter` of `KriaMediaEngine`, no
branding) in a macOS build, from a scratch program outside the repo. **Not a run on an iPhone or a
simulator.** No paid clip: the take is a synthetic 2 s, 24 fps, 720x1280 file served by the fake
provider and stored by the real take worker. The recipes are the ones the real Save pinned in
`test_cut_effects_postgres.py`'s project: three clips of 4 s, cuts at 4 s and 8 s, a 2 s effect on the
first. The recipe has since gained `visualVideos` in `required_capabilities`; its picture and sound
fields are as exported here. Every frame of every file carries its own number.

| Export | Frames | Changed from the plain cut | Result |
| --- | --- | --- | --- |
| Plain cut | 360 | | |
| With the effect | 360 | 90 to 149, showing frames 1 to 60 of the 62-frame take | Exact. Frame 89 is the first clip's and frame 150 the second clip's, as in the plain cut |
| Control: overlay one frame late | 360 | 91 to 150 | Caught |
| Control: take played from its first frame | 360 | 90 to 149, starting with the boundary picture | Caught |
| On the beat, with the creator's song | 366 and 366 | 97 to 156 | 60 frames, same length |

**Sound.** The mix the exporter reads, as 16-bit samples before the encoder, with uncompressed sources.
With and without the effect it is the same file by SHA-256, for the clips' own sound (576,000 samples a
channel) and with a song (585,024). A clip at 99.9% volume gives another hash, so the comparison can
fail. The encoded AAC is not compared by bytes: two exports of one recipe already differ by up to
0.001 of full scale.

Frames 88 to 91, 119, 120 and 148 to 151. Top: the plain cut. Middle: with the effect. Bottom: the
late control.

![Frames around the cut](kri-1827-cut-effect-frames.png)
