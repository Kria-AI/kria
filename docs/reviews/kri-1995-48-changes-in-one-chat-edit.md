# KRI-1995: up to 48 changes in one chat edit

## What the creator saw

"Rename these 20 players" was answered "That is more changes than I can apply in one go", because a
chat turn held at most 16 operations. The older editor path already allowed 48.

## Fix

`MAX_EDITOR_OPS` is 48. The prompt, the parser, the tool boundary, the planner and the compiler read
that one number, so the separate limit for older drafts is gone. Copilot prompt version
`2027-01-01-v162`.

## Timing test

The draft check (`editor_compile_check`) compiles the whole bundle once. When one operation is
refused it compiles again for every operation, which is the slowest case. Local container, edit
operations on text and clip length:

| Draft | 16 operations | 48 operations | 48, one refused |
|---|---|---|---|
| 48 texts, 60 clips | 0.2 s (cold) | 0.01 s | 0.3 s |
| 150 texts, 120 clips (the most a Save takes) | 0.02 s | 0.02 s | 0.7 s |

Writing the answer: an operation is roughly 70 tokens, so 48 are about 3,400 tokens, or 25 s at the
7.27 ms per token noted in `edit_copilot.py`. That is an estimate, not a live measurement. It fits
the 16,384 token answer limit and the 120 s call limit.

## Checks

`test_a_roster_of_renames_survives_parser_planner_and_compiler`: 20 renames go from the model's
answer through the parser, the planner and the tool boundary to the compiled draft. It fails with
the cap at 16. `test_planner_answers_an_oversized_bundle_instead_of_failing_the_turn` and
`test_editor_compiler_rejects_unsafe_or_stale_boundaries` still refuse 49.

The 21 copilot fixtures pinned to the prompt ask for far fewer than 16 changes, so the new number
cannot change their answers. They were re-stamped, not recorded again.

Not covered: no live model run and no phone.
