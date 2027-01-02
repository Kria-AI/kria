# KRI-1534 focused iPhone evidence

[Production PR #3056](https://github.com/Kria-AI/kria/actions/runs/53280031160)
fell back to the full app and failed an editor preview assertion after 55m 40s.
The two API shards finished within 286 seconds. The assertion remains intact.

On main at 9462d8ffde the whole app had changed since the last
[successful full build](https://github.com/Kria-AI/kria/actions/runs/53210169706).
The standalone compiler, all five sources, their five XCTest files, the project,
configuration, method parser and simulator script were unchanged.

I replayed the one-file diffs for #3056 and #3023 on separate local copies
of the proposed tree. Both plans reported run=true against 53210169706.
The production plan also reported rebuilding PasteboardIntake.swift.
To repeat, apply each PR's single Swift diff to a fresh checkout of this change,
commit it and run the following with GitHub CLI access. Set CI_JOURNEYS to
kri-524-creation for #3056 and an empty string for #3023.

```sh
CI_BASE=$(git rev-parse HEAD^) GITHUB_REPOSITORY=Kria-AI/kria \
  GITHUB_OUTPUT=/dev/stdout CI_JOURNEYS="$CI_JOURNEYS" python3 scripts/ios/focused_units.py plan
python3 -m unittest discover -s scripts/ios/tests -p test_helper_inputs.py
```

The controls reject changes to every recorded input, a missing file, a symlink,
altered compiler behavior and a contracts-only run with no native proof. A
newer full build with different inputs stops the search. No release or main
push uses this fallback. Timings on the independent hosted PRs are pending.
