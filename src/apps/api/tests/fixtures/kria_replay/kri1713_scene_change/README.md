# KRI-1713 scene change replay

`make kria-replay FIXTURE=kri1713_scene_change` runs `scripts/kria/score_kri1713_scene_change.py`.
`tests/routes/test_scene_change.py::test_c1_c3_c4_c11_the_chain` runs the same chain in CI. Both
drive `tests/kria/scene_change_chain.py` on a real `*_test` Postgres database. Nothing calls a
model or the network: the provider is replayed from this fixture and from `kri1723_scene_set`.

The chain starts from the KRI-1723 chain's two placed scenes and is the ticket's done-when:

1. Edit prompt on the first scene designs once, for the words under its card, and tells the
   designer no earlier scene. The new scene replaces the old one in the same card and window, as
   one new draft revision.
2. A Turkish word too long for its place is refused with a Turkish reason. Nothing is recorded
   or rendered.
3. Edit words on the new scene calls no model. The new document differs only in those words, and
   it plays in the same card and window.
4. Try again on the second scene designs its own prompt again and replaces it. The designer is
   told the scene it replaces (background type, node kinds, its words) and asked for a clearly
   different one. The replayed answer is hand-written, so this proves the ask reaches the
   designer, not that a model then designs differently.
5. A Save of the draft (the real commit preparation and device recipe, nothing persisted) pins
   both new scenes at their windows.
6. Undo brings back each earlier scene, newest first, and undoing twice changes the draft once.
   With no change left, the set's own Undo takes the scene out
   (`test_c11_c12_undo_comes_off_newest_first_then_the_set_undo_takes_it_out`).

| Fixture key | What it pins |
| --- | --- |
| `edit_prompt` | The scene, the creator's new prompt and the designer's answer to it. |
| `try_again` | The scene and the designer's second answer to its own prompt. |
| `edit_words` | The scene and the words she types, by key. |
| `too_long_tr` | A Turkish word wider than its box at the smallest readable size, in a Turkish chat. |
| `expect` | The card windows, the words each new scene shows, what Try again tells the designer of the earlier scene (`try_again_told`) and the refusal code. |

The scorecard writes `.dev/kri1713-scene-change/report.json` with each check, the operations and
the cards in the draft. Exit 0 means every check passed.
