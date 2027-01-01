# Focused iPhone checks for KRI-1534

[The original main-targeted run](https://github.com/Kria-AI/kria/actions/runs/53142644769)
took 611 seconds to finish the required checks, including 272.5 seconds to
build a temporary package and 183 seconds after the Mac job finished.

[Hosted simulator replay](https://github.com/Kria-AI/kria/actions/runs/53146735132)
ran `KRIA_IOS_TEST_MODE=isolated bash scripts/ios/verify.sh`. The simulator SDK
compiled the five sources in 16.4 seconds and linked the tests in 9.2 seconds.
Xcode took another 246.9 seconds including simulator startup. All 24 XCTest
methods passed in 1.68 seconds. The subsequent workflow assertion failed
because this diagnostic commit omitted the production routing YAML.
The complete proposed tree passed 557 CI tests and 199 iOS tooling tests locally.

Run `python3 -m unittest discover -s scripts/ios/tests -p test_swift_helper_scope.py`
on a Mac to replay both eligible edits and reject changed declarations, literals,
extra files, extra journeys, compiler directives and malformed body boundaries.
The Swift parser must identify exactly one reviewed body in both revisions.
Other paths require full validation. A selected helper still compiles from the PR
with all five standalone suites. The job checks the XCTest exit code and every
expected passing method. It retains fixture, journey and contract checks.
Main keeps the full app checks. Set CI_IOS_UNITS=full to disable this selection.

Measure from workflow creation through the last successful lint, test-api and
build-and-test check on independent PRs to main. Include queue time. The
standalone measurements above cannot establish the seven-minute target.
