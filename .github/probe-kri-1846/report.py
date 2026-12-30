"""One line per executed test from xcodebuild logs: runs, passes, failures, skips. Usage: report.py [--expect=<file with one id a line>] <title> <log>..."""

import re
import subprocess
import sys
from collections import Counter

LINE = re.compile(
    r"Test Case '-\[(\w+)\.(\w+) (\w+)\]' (passed|failed|skipped) \(([\d.]+) seconds\)"
)
SKIP = re.compile(r"-\[(\w+)\.(\w+) (\w+)\] : Test skipped(?: - (.*))?")
args = sys.argv[1:]
expect = [a.split("=", 1)[1] for a in args if a.startswith("--expect=")]
title, *logs = [a for a in args if not a.startswith("--expect=")]
commit = subprocess.run(
    ["git", "cat-file", "-p", "HEAD"], check=True, capture_output=True, text=True
).stdout
parents = re.findall(r"^parent (\w{40})$", commit, re.M)
print(f"## {title}\n\nSource: `{parents[-1] if parents else 'unknown'}`\n")
seen, order, skips = {}, [], []
for log in logs:
    text = open(log, errors="replace").read()
    skips += [(f"{b}/{k}/{n}", why) for b, k, n, why in SKIP.findall(text)]
    for bundle, klass, name, result, seconds in LINE.findall(text):
        key = f"{bundle}/{klass}/{name}"
        if key not in seen:
            seen[key] = []
            order.append(key)
        seen[key].append((result, float(seconds)))
total = Counter()
for key in order:
    results = Counter(result for result, _ in seen[key])
    last = seen[key][-1][0]
    total["tests"] += 1
    total[last] += 1
    total["run more than once"] += len(seen[key]) > 1
    total["with a failed run"] += results["failed"] > 0
print("Totals: " + ", ".join(f"{total[k]} {k}" for k in ("tests", "passed", "failed", "skipped", "run more than once", "with a failed run")))
for klass, count in sorted(Counter(key.rsplit("/", 1)[0] for key in order).items()):
    print(f"- {klass}: {count}")
print("\n| Test | Result of every run | Runs | Seconds |\n|---|---|---|---|")
for key in sorted(order):
    runs = seen[key]
    print(f"| {key} | {', '.join(result for result, _ in runs)} | {len(runs)} | {', '.join(f'{s:.0f}' for _, s in runs)} |")
# A test that fails and then reaches its own XCTSkip ends as "failed", so its skip shows only here.
print(f"\nSkip messages in the logs: {len(skips) or 'none'}")
for key, why in skips:
    print(f"- {key}: {why}")
if not order:
    sys.exit("no executed test found in the logs")
for path in expect:
    wanted = set(open(path).read().split())
    print(f"\nExpected {len(wanted)}: missing {sorted(wanted - set(order)) or 'none'}, not expected {sorted(set(order) - wanted) or 'none'}")
    if set(order) != wanted or total["passed"] != len(wanted) or total["run more than once"] or total["with a failed run"]:
        sys.exit("not every expected test passed in one run")
