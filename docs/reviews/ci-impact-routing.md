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
test reached shared dependencies and kept the full suite. No hosted speedup is
claimed here.

## Reproduction

Run these from the repository root.

- `python3 -m unittest discover -s scripts/ci -p 'test_api_tests.py'` passed 50 tests.
  The old static matrix failed the new workflow assertion. The controls cover
  missing coverage, deleted inputs, shared helpers, invalid paths and duplicates.
- `PYTHONPATH=scripts/ci python3 -m unittest test_select_tests.JourneyApiTestsTests test_select_tests.ApiRunnerPathTests -v`
  passed six tests including a replay of all registered journeys and checks
  that API tests referencing Swift files remain covered.

The PR target is seven minutes from first check start through the last of lint,
test-api and build-and-test. Compare GitHub timestamps for the same commit.
A green focused run cannot establish the duration for full or native changes.
