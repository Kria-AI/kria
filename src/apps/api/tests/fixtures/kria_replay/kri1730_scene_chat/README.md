# KRI-1730 add or change a scene from chat

`make kria-replay FIXTURE=kri1730_scene_chat` runs `scripts/kria/score_kri1730_scene_chat.py`.
`tests/kria/test_scene_chat_postgres.py::test_the_replay_chain_is_verified` runs the same chain in
CI. Both drive `tests/kria/scene_chat_chain.py` on a real `*_test` Postgres database.

**The copilot's answers are hand-written, not recorded model output.** They prove what runs behind
the two ops (the gate, the parser, the planner, the commit, the post-commit task and the
scene-set machinery), not that a live model picks them. The proposer and designer are replayed
from `kri1723_scene_set`. Nothing calls a model or the network.

The chain starts from the KRI-1723 chain's two placed scenes on a phone Talking edit:

1. "add a scene about the formation", the proposer marking the 4-3-3 idea `asked`: after the
   commit the 4-3-3 is a set already answered, its row `making`, and the other idea is the one
   ask (room for three). Both carry origin `chat` and her words. Nothing is designed yet.
2. The phone's make loop (the make route for every `making` row, as `SceneSetCoordinator`
   does) designs the 4-3-3 once and places it over her words (6.2 to 9.6 s: the window runs
   to the quote's last word, "formation"), with no pick.
3. The Turkish ask "antrenman günlerini gösteren bir sahne": a Turkish reply, her Turkish words
   as the request, the training days made and placed (14.857 to 16.857 s: the passage lasts
   1.943 s, so the scene is the 2 s minimum).
4. Only the two named scenes are designed; an offered idea waits for her pick.
5. "try that scene again": one change, recorded `making` with no lease; the phone's resume poll
   (`{}`) designs it, the render task makes it, the next poll swaps it in the same card.
6. "make the scene show the 4-4-2 instead": her words are the prompt (`prompt_by_creator`).
7. A Turkish word too long for its place is refused in Turkish; nothing is recorded.
8. A card the snapshot does not list is never invented.
9. Every changed scene keeps its window beside the named ones.

| Fixture key | What it pins |
| --- | --- |
| `turns.<name>.message` | What she types. |
| `turns.<name>.asked` | The sentences whose ideas the proposer marks `asked` (kri1723's answer, hand-written). |
| `turns.<name>.copilot` | The copilot's hand-written answer (`{card}` is the scene's card id). |
| `turns.<name>.answer` | The designer's answer for that change. |
| `expect` | The windows, the named scenes and the words each new scene shows. |

The scorecard writes `.dev/kri1730-scene-chat/report.json` with each check. Exit 0 means every
check passed.
