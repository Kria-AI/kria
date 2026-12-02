# KRI-1730 add or change a scene from chat

`make kria-replay FIXTURE=kri1730_scene_chat` runs `scripts/kria/score_kri1730_scene_chat.py`.
`tests/kria/test_scene_chat_postgres.py::test_the_replay_chain_is_verified` runs the same chain in
CI. Both drive `tests/kria/scene_chat_chain.py` on a real `*_test` Postgres database.

**The copilot's answers are hand-written, not recorded model output.** They prove what runs behind
the two ops (the gate, the parser, the planner, the commit, the post-commit task and the
scene-set machinery), not that a live model picks them. The proposer and designer are replayed
from `kri1723_scene_set`. Nothing calls a model or the network.

The chain starts from the KRI-1723 chain's two placed scenes on a phone Talking edit:

1. "add a scene about the formation": the reply says ideas are coming, and after the commit one
   set opens with origin `chat` and her words as its request.
2. The same ask in Turkish: a Turkish reply, her Turkish words as the request.
3. Nothing is designed or rendered before her pick.
4. "try that scene again": one change, recorded `making` with no lease; the phone's resume poll
   (`{}`) designs it, the render task makes it, the next poll swaps it in the same card.
5. "make the scene show the 4-4-2 instead": her words are the prompt (`prompt_by_creator`).
6. A Turkish word too long for its place is refused in Turkish; nothing is recorded.
7. A card the snapshot does not list is never invented.
8. Every changed scene keeps its window.

| Fixture key | What it pins |
| --- | --- |
| `turns.<name>.message` | What she types. |
| `turns.<name>.copilot` | The copilot's hand-written answer (`{card}` is the scene's card id). |
| `turns.<name>.answer` | The designer's answer for that change. |
| `expect` | The windows and the words each new scene shows. |

The scorecard writes `.dev/kri1730-scene-chat/report.json` with each check. Exit 0 means every
check passed.
