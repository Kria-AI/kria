# KRI-1716 scenes planned with the first video

`make kria-replay FIXTURE=kri1716_scene_planned` runs `scripts/kria/score_kri1716_scene_planned.py`.
`tests/kria/test_scene_planned_postgres.py::test_done_when_*` runs the same chain in CI. Both drive
`tests/kria/scene_planned_chain.py` on a real `*_test` Postgres database
(`DATABASE_URL=postgresql://…/<name>_test`). Nothing calls a model or the network: the provider is
replayed from `fixture.json`.

The chain is the ticket's done-when, one request, one confirm, and the first video carries two
scenes:

1. A creator's Talking take, before its first video. Her request names one scene. The draft turn
   left its render approval waiting (seeded as that turn's commit leaves it).
2. Kria proposes once and writes two sets: the named scene, already picked, and one ask with the
   three other ideas, capped at three. Nothing is designed or rendered yet.
3. The phone makes the named scene without a pick. She confirms one idea; the others pass.
4. Both scenes are designed once and rendered into Visuals. No draft is written: there is no
   video to place onto.
5. Her approval dispatches the real job, and the real Talking worker compiles the first video.
   Its full-screen track plays both scenes, muted, where the real words say their quotes (the
   take's understanding times each word by its share of a sentence, 0.3 s early here).
6. When the video is made, both rows show the scene the video already has (the card the render
   placed, no new draft), and no second set is offered for that video.

| Fixture key | What it pins |
| --- | --- |
| `request` | Her message; its second sentence names the formation scene. |
| `take.understanding` | The take's sentences as the clip's understanding holds them before approval. |
| `take.whisper` | The same lines as the worker's transcript hears them, 0.3 s later. |
| `proposer_answer` | The proposer's answer, replayed; the formation idea is `asked`. |
| `designer_answers` | One answer per prompt. |
| `pick` | The one idea she confirms. |
| `expect` | The named and offered titles, the ask's cap, the prompts designed, each scene's window in the first video by its prompt (from `take.whisper`; swapping the two scenes fails it) and the earlier estimate it must not use. |

The scorecard writes `.dev/kri1716-scene-planned/report.json` with each check and the first
video's scene clips. Exit 0 means every check passed.
