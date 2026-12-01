# KRI-1723 scene set replay

`make kria-replay FIXTURE=kri1723_scene_set` runs `scripts/kria/score_kri1723_scene_set.py`.
`tests/routes/test_scene_set_backend.py::test_w2_*` runs the same chain in CI. Both drive
`tests/kria/scene_set_chain.py` on a real `*_test` Postgres database
(`DATABASE_URL=postgresql://…/<name>_test`). Nothing calls a model or the network: the provider
is replayed from `fixture.json`.

The chain is the ticket's done-when:

1. A phone Talking video is made, and the server opens a scene set in the quiet thread.
2. The set holds four text-only ideas. Nothing is designed or rendered yet.
3. The creator picks two of the four and edits the prompt of one.
4. Each picked scene is designed once, made into a video in Visuals by the real render task, and
   placed full screen over its passage as a new draft revision. A Save of that draft (the real
   commit preparation and device recipe, nothing persisted) plays both scenes muted on the
   full-screen track at their windows.
5. Undo takes out exactly the first scene. The second stays, and undoing twice changes the draft
   once.

| Fixture key | What it pins |
| --- | --- |
| `take` | The take's sentences on the take clock, its caption cues one second early (as after a cleanup cut, so a loader that read them would misplace every scene), a full-screen card at 17.0 to 18.5 s and a card on top of the video in the hook (0.5 to 2.0 s). Both cards' windows are taken. |
| `proposer_answer` | The proposer's answer, replayed. The third idea's line invents "40 shots". |
| `designer_answers` | One answer per prompt. The edited prompt names "40 shots" as the creator's own words. |
| `picks` | Ideas 1 and 3; idea 3 with the creator's edit. |
| `expect` | The four ideas, the two prompts designed (once each), the two card windows, and the figure her edit lets through. |

The scorecard writes `.dev/kri1723-scene-set/report.json` with each check, the operations and the
cards in the draft. Exit 0 means every check passed.
