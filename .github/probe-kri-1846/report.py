"""One line per executed test from xcodebuild logs: runs, passes, failures, skips. Usage: report.py <title> <log>..."""

import re
import subprocess
import sys
from collections import Counter

LINE = re.compile(
    r"Test Case '-\[(\w+)\.(\w+) (\w+)\]' (passed|failed|skipped) \(([\d.]+) seconds\)"
)
title, logs = sys.argv[1], sys.argv[2:]
commit = subprocess.run(
    ["git", "cat-file", "-p", "HEAD"], check=True, capture_output=True, text=True
).stdout
parents = re.findall(r"^parent (\w{40})$", commit, re.M)
print(f"## {title}\n\nSource: `{parents[-1] if parents else 'unknown'}`\n")
seen, order = {}, []
for log in logs:
    for bundle, klass, name, result, seconds in LINE.findall(
        open(log, errors="replace").read()
    ):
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
print("\n| Test | Result | Runs | Seconds |\n|---|---|---|---|")
for key in sorted(order):
    runs = seen[key]
    print(f"| {key} | {runs[-1][0]} | {len(runs)} | {', '.join(f'{s:.0f}' for _, s in runs)} |")
if not order:
    sys.exit("no executed test found in the logs")
