# iPhone dictation language handoff

KRI-1328 follow-up. English speech was reported to become Turkish after the live
words appeared. The original audio is not retained. This replay tests the
observable change when Stop finalizes the composer, not the language of a later
AI chat reply.

| Input at Stop | Expected in the composer |
| --- | --- |
| Substantive English preview, all-Turkish replacement | Keep the English preview and typed prefix |
| Short, unreliable preview, complete Turkish result | Use the Turkish result |
| Turkish result that preserves part of a mixed English/Turkish request | Keep the mixed result, even within one sentence |
| HTTP result arrives after dictation was canceled | Keep the visible text and the previously accepted language for the next take |

The iPhone tests use the production controller and replay the microphone output
and server answer. They do not call Apple Speech or the transcription provider.
The cancellation case uses the app's real HTTP client and a local URL protocol
stub, with no outbound request. There is no change to provider auto-detection,
the language of AI replies, or the video export path.
