# Native proof after a contracts-only push

On 1 January 2027 the [full iPhone run](https://github.com/Kria-AI/kria/actions/runs/53058372845)
built the app, ran its unit tests and checked compiled strings on attempt 3.
The [next successful push](https://github.com/Kria-AI/kria/actions/runs/53077618627)
ran portable contracts only. The selector stopped finding proof for the same
Swift change while [#3023](https://github.com/Kria-AI/kria/pull/3023) waited for a runner.

At base 72ba089d56 the original planner returned no isolated selection. The
updated planner found 53058372845. The intervening changes were version
metadata and a backend process counter with its tests.

After a skip, inspect up to five recent successful ancestor pushes in total.
Only the exact successful native job and steps establish proof. Check all
changed inputs from the actual build through the PR base using the same
classifier as the native selector. A changed input, unreadable history or
missing proof keeps the full build. Production changes never enter this path.

Run `python3 -m unittest discover -s scripts/ios/tests -p test_native_proof_history.py`
to replay a skipped push, a failed build, a verified ancestor, intervening
native changes and a history containing only skips. Both tests failed before
the change and passed after it. This fixes selection only. Hosted runner
availability and the seven-minute target must be measured separately.
