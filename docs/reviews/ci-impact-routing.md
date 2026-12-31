# API test routing for pull requests

On the checkout based on 797986af74, the full suite contained 2,408 files.
The old matrix always started six jobs when API coverage was selected.
The new matrix preserves that path for this workflow change and backend code.

| Single changed path | Files | Runners | Historical test seconds |
| --- | ---: | ---: | ---: |
| src/apps/ios/Tests/KriaTests/ChatWorkspaceTests.swift | 187 | 2 | 710 |
| src/apps/api/tests/evals/test_suggestion_gates_ci_guard.py | 201 | 4 | 1,708 |
| src/apps/api/tests/test_encoder_policy.py | 2,408 | 6 | 13,772 |

These are local replays. The estimates sum measured test durations, using
0.5 seconds for unmeasured files. They exclude setup and queuing. The encoder
test reached shared dependencies and kept the full suite. The hosted checks below measure elapsed time separately.

## Reproduction

Run these from the repository root.

- `python3 -m unittest discover -s scripts/ci -p 'test_api_tests.py'` passed 51 tests.
  The old static matrix failed the new workflow assertion. The controls cover
  missing coverage, deleted inputs, shared helpers, invalid paths and duplicates.
- `PYTHONPATH=scripts/ci python3 -m unittest test_select_tests.JourneyApiTestsTests test_select_tests.ApiRunnerPathTests -v`
  passed six tests including a replay of all registered journeys and checks
  that API tests referencing Swift files remain covered.

The PR target is seven minutes from first check start through the last of lint,
test-api and build-and-test. Compare GitHub timestamps for the same commit.
A green focused run cannot establish the duration for full or native changes.

## Hosted PR checks and reach

The validation branch is 65c27ecb04 with its name added to the CI trigger.
These draft PRs exercise the same three jobs, without main branch protection
or the main-only metadata check. Times start at workflow creation, including
queue delays, and end at the last required job. They exclude review and merge.

| PR | API files | API runners | First result |
| --- | ---: | ---: | ---: |
| [Carousel](https://github.com/Kria-AI/kria/actions/runs/53000749783/attempts/1) | 146 | 1 | 7m 42s |
| [Catalog](https://github.com/Kria-AI/kria/actions/runs/53000775043) | 142 | 1 | 6m 19s |
| [Postgres guards](https://github.com/Kria-AI/kria/actions/runs/53001560575) | 201 | 4 | 4m 59s |

Carousel waited 200 seconds before its API job started. The guard occupied
109.6 and 93.1 worker seconds on the first two PRs and 34.8 seconds after
batching on the third. The three diffs and queue conditions differ.

For a reach estimate, take the last 180 first-parent commits ending at
797986af74, keeping subjects containing `(#` and excluding `[skip ci]`.
Replay each parent-to-commit path diff with the current test inventory and
journey registry. Of 90 diffs, 18 qualified for focused routing after adding
Core, DesignSystem, UI test sources and review notes. These selected 41 API
jobs in total instead of 108. The other 72 diffs receive no savings from this
rule. This replay measures scheduling decisions only. Native selection is
unchanged and full-suite changes remain above seven minutes.
