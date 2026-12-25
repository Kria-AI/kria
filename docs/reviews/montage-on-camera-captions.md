# On-camera montage captions

## Acceptance

A creator asked for very fast photos, some longer video moments and a few meaningful
transcribed sentences. Each line should be heard and read while its own shot is visible.
Photos should stay still and keep people in frame. A later request to caption selected
clips should leave picture cuts, sound and existing text intact. Undo should remove the
new captions together. A missing or stale line should leave the edit unchanged.

## Observations

One private local replay used the original request, clip descriptions and timed transcripts
with Gemini 3.1 Pro Preview. Main Creator selected three sentences on its first attempt
(38,812 input tokens, 728 output tokens, 4,226 thinking tokens, $0.137072).
The local approval check and phone compiler agreed on the 53 shots. Replaying the saved
response after integrating the chat Undo changes produced the same recipe after sorting
the capability set. No source footage, transcript or private job identifier is in this report.

The Mac export through KriaMediaEngine used local video proxies and original photos.
The 1920 × 1080 result ran for 1,935 frames at 30 fps. Inspecting the picture and listening
to each source and the export confirmed the three lines belonged to the visible clips.
They began around 14.8, 30.2 and 50.2 seconds. Only those three video cuts had camera
sound. The last line ended before the next sentence began. Matching waveforms found
less than 54 ms of offset on all three. Four runs of four static photos used 10 or 11
frames each. Swapping the first two speakers while preserving every cut time failed the
source identity comparison. The separately scored preview was excluded from the speech check.

## Repeatable checks

- `bash scripts/check-api.sh test tests/kria/test_montage_caption_audio.py` covers the
  named video scope, unknown IDs, long and short lines, mixed photo timing, native text
  layers and camera volume. The fixture uses synthetic speech.
- `bash scripts/check-api.sh test tests/services/test_montage_chat_captions.py tests/kria/test_chat_undo_postgres.py`
  exercises named sources, stale picks, repeat occurrences, playback rates and Undo.
- `bash scripts/check-api.sh test tests/services/test_phone_speech_montage_job.py`
  checks edits to a published speech montage with separate voice and photo tracks.

This is local evidence for the montage and editor paths. The live sample used Gemini.
The production model, rollout and a full-resolution device export require separate checks.
