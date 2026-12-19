# fenerbahce-lask-research

Prod thread b165db1a (2026-12-19). The creator asked for "details from the match" over her
Salzburg and Linz footage. Over 14 minutes, research ran 7 times. It told her "The source search
returned no usable cited facts" after searches that had returned 9 facts. It held back every draft,
said "Your current draft is unchanged" after a steer had cancelled her only approval card, and
approved copy for a cancelled turn two minutes after that turn was stopped.

    make kria-replay FIXTURE=fenerbahce-lask-research

The scorecard is `scripts/kria/score_fenerbahce_lask_research.py`, and
`tests/kria/test_fenerbahce_lask_research_replay.py` runs it in CI. It replays the recorded agent
answers through the real `research_preview.with_research`, `run_task_body`, `prepare`,
`researched_text` and the agent runtime's retry and deadline handling. It runs on a virtual clock
with each call's recorded latency. No model call, no network.

## What the fixture holds

| Key | What |
| --- | --- |
| `agent_runs` | Every research agent run in the thread, tagged by execution (`<turn>#<n>`): outcome, latency, attempts, a short error, the writer's answer (or the malformed raw answer), the reviewer's verdict, and the facts each search returned. |
| `footage` | The footage snapshot the writer read (slot timing, on-screen text, clip descriptions, existing labels), per turn. It reproduces the recorded research windows exactly. |
| `requests` / `turn_requests` | The full request each turn researched, keyed by a short hash. |
| `turns` | Each turn's planning runs (epochs, per-call milliseconds) and timestamps. |
| `timeline` | The chat replies, approvals and cancels from sequence 12 on. |

Removed: the user id, storage paths and library ids. Media ids are replaced by `clip-NN`, and
provider error text is cut to 60 characters.

## What it shows

| Turn | What happened in prod | Replayed on main | Replayed after the fix |
| --- | --- | --- | --- |
| 93e2b741 | 3 epochs over 483 s. The inline correction died at the turn deadline. The background task was killed by Celery's soft limit. The second task's writer answer was malformed (`visual_quote: "TO"`, under the 4-character minimum). The reply said "no usable cited facts". | 480 s, same reply | 118 s, one run: no time is left for a correction, so the reviewer's rejection is the reason, and the draft goes ahead without the sourced text |
| 93e2b741 (writer) | The malformed writer answer on its own | "no usable cited facts" | "Sources were found, but the text written from them came back malformed." |
| 967f7eae | The reviewer rejected a recap for a qualifier. The correction wrote "Guendouzi put us 1-0 up.", and the number check failed the final round. The draft was held. | same reply | "A written line gave a number its sources don't state." and an approvable draft |
| 8d0ef40e | Steered away at 05:35:46. Its correction writer got 504s at 05:36:46, research was enqueued for the cancelled turn, and that task approved copy at 05:37:57. | same orphan approval | no background research starts |
| (stall) | A search that never answers, on every attempt | 4 runs, 713 s, then "taking longer" | 2 runs, 1 background task, 371 s (281 s when planning leaves no time to research inline), then an approvable draft that says the check took too long |
