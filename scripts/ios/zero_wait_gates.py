#!/usr/bin/env python3
"""Judge a `scripts/ios/bench.sh` result against the Zero-wait Kria gates (KRI-1673).

  zero_wait_gates.py test-results/ios/bench/zw-base-<sha>-sim.json
  zero_wait_gates.py result.json --require A5,B2      # exit 1 unless A5 and B2 pass

Prints one row per gate: PASS, FAIL or NO DATA, with every value the verdict was read from. A gate is NO DATA when
its scenario did not run or did not do its work (the proof column: five clips attached, a frame admitted, a Save
that reached "Saved"), so a scenario that broke can never read as a pass. Without `--require` the exit code is 0.

The perf tests record these values and stay green; this script is the only judge. On the baseline most gates fail:
each Zero-wait change turns one of them green, and its PR runs this with `--require <id>`.

Stdlib only; runs with any Python 3.
"""
from __future__ import annotations

import argparse
import json
import operator
import sys
from dataclasses import dataclass, field
from pathlib import Path

OPS = {"==": operator.eq, "<=": operator.le, ">=": operator.ge, "<": operator.lt, ">": operator.gt}

UPLOAD = "testPickFiveClipsToAttached"
UPLOAD_BLOCKED_EXPORT = "testPickFiveClipsExporterBlocked"
UPLOAD_UNTICK = "testPickFiveClipsUntickEarly"
UPLOAD_RESERVE = "testPickFiveClipsReserveDelayed"
UPLOAD_PUT_BLOCKED = "testPickFiveClipsPutBlocked"
EDIT_TEXT = "testEditTextToFrame"
EDIT_TRIM = "testEditTrimToFrame"
EDIT_REORDER = "testEditReorderToFrame"
SAVE = "testSaveRebaseDownloads"
REOPEN = "testEditorOpenFromDisk"
LAUNCH = "testColdLaunchCapabilitiesSlow"
GALLERY = "testGalleryOpenSlowList"
IMAGES = "testReopenImageFetches"

SCENARIOS = [
    UPLOAD, UPLOAD_BLOCKED_EXPORT, UPLOAD_UNTICK, UPLOAD_RESERVE, UPLOAD_PUT_BLOCKED,
    EDIT_TEXT, EDIT_TRIM, EDIT_REORDER, SAVE, REOPEN, LAUNCH, GALLERY, IMAGES,
]


@dataclass(frozen=True)
class Check:
    """One value and what it must be. `key` is `<test>/<counter>` or, with `metric=True`, a metric's median."""

    key: str
    op: str
    want: float
    metric: bool = False

    def read(self, result: dict) -> float | None:
        if self.metric:
            entry = result["metrics"].get(self.key)
            return None if entry is None else entry["median"]
        return result["counters"].get(self.key)

    def holds(self, value: float) -> bool:
        return OPS[self.op](value, self.want)

    def show(self, value: float | None) -> str:
        seen = "missing" if value is None else f"{value:g}"
        return f"{self.key.partition('/')[2]}={seen} (want {self.op} {self.want:g})"


@dataclass(frozen=True)
class Gate:
    id: str
    title: str
    checks: list[Check]
    # The scenario did its work: without these the checks above describe a run that never happened.
    proof: list[Check] = field(default_factory=list)

    def judge(self, result: dict) -> tuple[str, str]:
        proofs = [(check, check.read(result)) for check in self.proof]
        values = [(check, check.read(result)) for check in self.checks]
        if any(value is None for _, value in values + proofs) or not all(check.holds(value) for check, value in proofs):
            return "NO DATA", self.describe(values, proofs)
        return ("PASS" if all(check.holds(value) for check, value in values) else "FAIL"), self.describe(values, proofs)

    @staticmethod
    def describe(values: list, proofs: list) -> str:
        """`test: value (want ...), ...` per scenario, the judged values first and the proof of work after `proof:`."""
        def by_test(pairs: list) -> str:
            tests: dict[str, list[str]] = {}
            for check, value in pairs:
                tests.setdefault(check.key.partition("/")[0], []).append(check.show(value))
            return "; ".join(f"{test}: " + ", ".join(shown) for test, shown in tests.items())
        return by_test(values) + (" — proof: " + by_test(proofs) if proofs else "")


def c(test: str, name: str, op: str, want: float) -> Check:
    return Check(f"{test}/{name}", op, want)


def m(test: str, metric: str, op: str, want: float) -> Check:
    return Check(f"{test}/{metric}", op, want, metric=True)


FIVE_ATTACHED = [c(UPLOAD, "upload.attached", "==", 5), c(UPLOAD, "upload.puts", "==", 5), c(UPLOAD, "upload.failures", "==", 0)]

GATES = [
    Gate("A1", "thumbnail shown while the exporter is blocked",
         [c(UPLOAD_BLOCKED_EXPORT, "thumb.whileExportBlocked", "==", 1)],
         [c(UPLOAD_BLOCKED_EXPORT, "export.blockedMs", ">=", 1000), c(UPLOAD_BLOCKED_EXPORT, "upload.attached", "==", 5)]),
    Gate("A2", "untick inside 500 ms leaves 0 requests and 0 tmp files; export starts with no fixed delay",
         [c(UPLOAD_UNTICK, "untick.requests", "==", 0), c(UPLOAD_UNTICK, "untick.tmpFiles", "==", 0),
          c(UPLOAD_UNTICK, "export.startDelayMs", "<", 100)],
         [c(UPLOAD_UNTICK, "untick.afterMs", "<", 500), c(UPLOAD_UNTICK, "upload.attached", "==", 4)]),
    Gate("A3", "0 bytes rehashed after the Photos export for Photos picks",
         [c(UPLOAD, "sha256.pickBytes", "==", 0)], FIVE_ATTACHED),
    Gate("A4", "proxy gate active count is 0 during a delayed reserve",
         [c(UPLOAD_RESERVE, "gate.proxy.duringReserve", "==", 0)],
         [c(UPLOAD_RESERVE, "reserve.delayMs", ">=", 1000), c(UPLOAD_RESERVE, "upload.attached", "==", 5)]),
    Gate("A5", "0 GET project/thread per attach",
         [c(UPLOAD, "upload.fullReads", "==", 0)], FIVE_ATTACHED),
    Gate("A7", "with PUT blocked, Send is enabled; 0 turn POSTs before the last attach, exactly 1 after",
         [c(UPLOAD_PUT_BLOCKED, "send.enabledWhilePutBlocked", "==", 1),
          c(UPLOAD_PUT_BLOCKED, "upload.turns.beforeLastAttach", "==", 0),
          c(UPLOAD_PUT_BLOCKED, "upload.turns.afterLastAttach", "==", 1)],
         [c(UPLOAD_PUT_BLOCKED, "put.holdMs", ">=", 1000), c(UPLOAD_PUT_BLOCKED, "upload.attached", "==", 5)]),
    Gate("B1", "source.download == 0 and sha256.files == 0 across Save and reopen",
         [c(SAVE, "save.source.download", "==", 0), c(SAVE, "save.sha256.files", "==", 0),
          c(SAVE, "reopen.source.download", "==", 0), c(SAVE, "reopen.sha256.files", "==", 0)],
         [c(SAVE, "save.saved", "==", 1), c(SAVE, "reopen.opened", "==", 1),
          c(SAVE, "open.source.download", ">=", 1), c(SAVE, "open.sha256.files", ">=", 1)]),
    Gate("B2", "editor.preview.build == 0 and the preparing label never shown across a text-only Save",
         [c(SAVE, "save.editor.preview.build", "==", 0), c(SAVE, "save.editor.preparingLabel.shown", "==", 0)],
         [c(SAVE, "save.saved", "==", 1), c(SAVE, "open.editor.preview.build", ">=", 1)]),
    Gate("B4", "0 requests before the first frame on warm reopen",
         [c(REOPEN, "editor.requestsBeforeFrame", "==", 0)],
         [c(REOPEN, "editor.frames", ">=", 1)]),
    Gate("C1", "capabilities delayed 10 s: transcript rows within 1 s, recovery view never shown; gallery rows before the list response",
         [m(LAUNCH, "Duration (launch.toPixels)", "<=", 1.0), c(LAUNCH, "workspace.recovery.shown", "==", 0),
          c(GALLERY, "gallery.rowsBeforeList", "==", 1)],
         [c(LAUNCH, "transcript.shown", "==", 1), c(LAUNCH, "capabilities.delayMs", ">=", 10000),
          c(GALLERY, "gallery.rows.shown", "==", 1), c(GALLERY, "gallery.listDelayMs", ">=", 1000)]),
    Gate("C2", "0 image fetches on reopen",
         [c(IMAGES, "gallery.reopen.imageFetches", "==", 0), c(IMAGES, "gallery.relaunch.imageFetches", "==", 0),
          c(IMAGES, "chat.reopen.imageFetches", "==", 0)],
         [c(IMAGES, "gallery.first.imageFetches", ">=", 1), c(IMAGES, "chat.first.imageFetches", ">=", 1)]),
]

# Every scenario must report the stall count, and report zero.
STALLS = [c(test, "main.stalls250", "==", 0) for test in SCENARIOS]


def judge_stalls(result: dict) -> tuple[str, str]:
    values = [(check, check.read(result)) for check in STALLS]
    missing = [check.key.partition("/")[0] for check, value in values if value is None]
    stalled = [f"{check.key.partition('/')[0]}={value:g}" for check, value in values if value]
    detail = "; ".join(filter(None, [
        "stalled: " + ", ".join(stalled) if stalled else f"{len(values) - len(missing)} scenarios at 0",
        "not measured: " + ", ".join(missing) if missing else "",
    ]))
    return ("NO DATA" if missing else "FAIL" if stalled else "PASS"), detail


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("result", help="a bench result JSON (test-results/ios/bench/<label>-<sha>-<dest>.json)")
    parser.add_argument("--require", default="", help="comma-separated gate ids that must pass, e.g. A5,B2")
    args = parser.parse_args()
    result = json.loads(Path(args.result).read_text())
    required = {name.strip().upper() for name in args.require.split(",") if name.strip()}
    unknown = required - {gate.id for gate in GATES} - {"R1"}
    if unknown:
        parser.error("unknown gate id: " + ", ".join(sorted(unknown)))

    print(f"Zero-wait gates for **{result['label']}** ({result['sha']}, {result['dest']})\n")
    print("| gate | verdict | what it wants | observed |")
    print("|---|---|---|---|")
    failed = []
    rows = [(gate.id, gate.title, *gate.judge(result)) for gate in GATES]
    rows.append(("R1", "main.stalls250 == 0 in every scenario", *judge_stalls(result)))
    for gate_id, title, verdict, detail in rows:
        print(f"| {gate_id} | {verdict} | {title} | {detail} |")
        if gate_id in required and verdict != "PASS":
            failed.append(f"{gate_id} ({verdict})")
    if failed:
        print("\nRequired gates not passing: " + ", ".join(failed), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
