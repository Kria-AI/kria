# iPhone unit-only PR timing

The target is under seven minutes from creation of a pull request workflow
targeting main to the last of lint, test-api and build-and-test. It includes
runner waits and excludes review and merge. This is an internal CI change.
No app behavior changes.

## Eligibility

Only changes confined to the five XCTest modules named in
`scripts/ios/focused_units.py` can use this route. There must be no UI or
journey selection. Compare the checked-out merge tree to the exact PR base.
Missing or deleted files, mixed changes and unknown paths keep the normal
Xcode job. Set CI_IOS_UNITS=full or CI_MAC_SELECTION=full to disable it.

A successful ancestor push on main must show successful native build, unit
and compiled string checks. A skipped Mac job is insufficient. The app inputs
must still match that revision. The only exceptions are the PR-only runner
and its Python tests. The existing Linux contract, localization, API, CI
self-tests and final checks continue running. Full application builds keep
their existing coverage on main and for any product change.

The focused job copies the five production Swift sources and five test files
into a temporary Swift 6 package targeting iOS 18. It runs the whole package
on an iPhone simulator. A failed build or a missing individual passing result
fails the job. Tests that need the app lifecycle, resources or generated
clients belong in the full path.

## Evidence

- On [the prior full run](https://github.com/Kria-AI/kria/actions/runs/53002831444/job/164113655734)
  the Xcode compilation took 705 seconds and unit execution took 2,095 seconds.
- A local iPhone 17 Pro Max simulator run through the shared native slot and
  `KRIA_IOS_TEST_MODE=isolated bash scripts/ios/verify.sh` completed in
  26.786 seconds. All 24 XCTest methods passed. This is a local observation,
  not a hosted timing.
- `python3 -m unittest discover -s scripts/ios/tests -p test_focused_units.py`
  passed five controls including skipped baseline jobs, missing test results,
  mixed diffs, and drift between the app and its baseline.
- At base 7c2c914569, the history check found the successful native build and
  compiled string steps in [run 53020323838](https://github.com/Kria-AI/kria/actions/runs/53020323838).
  The infrastructure diff itself requires full CI.
