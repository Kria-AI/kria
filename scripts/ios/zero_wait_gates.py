#!/usr/bin/env python3
"""Judge a `scripts/ios/bench.sh` result against the Zero-wait Kria gates (KRI-1673).

  zero_wait_gates.py test-results/ios/bench/zw-base-<sha>-sim.json
  zero_wait_gates.py result.json --require A5,B2      # exit 1 unless A5 and B2 pass
  zero_wait_gates.py result.json --require R1:testSaveRebaseDownloads   # one scenario's stall row; R1 = every one

Prints one row per gate: PASS, FAIL or NO DATA, with every value the verdict was read from. A gate is NO DATA when
its scenario did not run or did not do its work (the proof: five clips attached, a frame admitted, a Save the server
committed), so a scenario that broke can never read as a pass. An `==` check is also NO DATA when its iterations
disagree or a value is fractional (an average from a log written before per-iteration lines): a fractional average
is not a count any iteration saw. Context values are shown but never judged. Without `--require` the exit code is 0.

The perf tests record these values and stay green; this script is the only judge. On the baseline most gates fail:
each Zero-wait change turns one of them green, and its PR runs this with `--require <id>`.

Two gates the bench cannot fully prove, by construction:
  A1  The bench's picks are not real Photos assets, so nothing can draw a library thumbnail at the tap: the fix needs
      a thumbnail-provider seam in production code, which its PR adds and feeds here. Until then A1 reads FAIL for
      the right reason. `thumb.whileExportBlocked` comes from the pending row's own view appearing with an image
      (`upload.thumbnail.shown`), never from a fixture hook.
  A3  The streaming hash belongs in the real Photos exporter, which the bench replaces (`LibraryAssetExporting`).
      The bench proves only the consumer side: 0 bytes of a picked original rehashed by `SHA256Fingerprinter` when
      the fingerprint is already known. The A3 PR needs its own end-to-end check of the real exporter.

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
SAVE_LOCAL = "testSaveRebaseLocalOriginals"
REOPEN = "testEditorOpenFromDisk"
LAUNCH = "testColdLaunchCapabilitiesSlow"
GALLERY = "testGalleryOpenSlowList"
IMAGES = "testReopenImageFetches"
DELTA = "testDeltaWithEventsRequests"
DELTA_OMITTED = "testDeltaCarriedStateOmitted"

# What each scenario's `main.stalls250` covers. The stall probe starts when the chat workspace first appears
# (`PerfCountersWindow.installIfNeeded`, from its `onAppear`), so launch work before that is never counted.
STALL_SCOPE = {
    UPLOAD: "per launch, workspace to settled upload",
    UPLOAD_BLOCKED_EXPORT: "one launch, workspace to settled upload",
    UPLOAD_UNTICK: "one launch, workspace to settled upload",
    UPLOAD_RESERVE: "one launch, workspace to settled upload",
    UPLOAD_PUT_BLOCKED: "one launch, workspace to settled upload",
    EDIT_TEXT: "per edit (delta)",
    EDIT_TRIM: "per edit (delta)",
    EDIT_REORDER: "per edit (delta)",
    SAVE: "one launch, workspace to reopened editor (session total)",
    SAVE_LOCAL: "one launch, workspace to reopened editor (session total)",
    REOPEN: "per launch, workspace to reopen frame (session total)",
    LAUNCH: "per launch, workspace to transcript",
    GALLERY: "per launch, workspace to first rows",
    IMAGES: "sum of three launches (session totals)",
    DELTA: "one launch, workspace to settled reply",
    DELTA_OMITTED: "one launch, workspace to settled reply",
}

VARIES = object()


@dataclass(frozen=True)
class Check:
    """One value and what it must be. `key` is `<test>/<counter>` or, with `metric=True`, a metric's median."""

    key: str
    op: str
    want: float
    metric: bool = False

    def read(self, result: dict):
        """The value, None when it was not measured, or VARIES for an `==` check its iterations disagree on."""
        if self.metric:
            entry = result["metrics"].get(self.key)
            return None if entry is None else entry["median"]
        value = result["counters"].get(self.key)
        if value is None or self.op != "==":
            return value
        samples = result.get("counter_values", {}).get(self.key) or [value]
        if len(set(samples)) > 1 or any(sample != int(sample) for sample in samples):
            return VARIES
        return value

    def holds(self, value) -> bool:
        return value is not VARIES and OPS[self.op](value, self.want)

    def show(self, value, result: dict) -> str:
        name = self.key.partition("/")[2]
        if value is VARIES:
            samples = result.get("counter_values", {}).get(self.key)
            seen = "varies " + ("[" + ", ".join(f"{v:g}" for v in samples) + "]" if samples else f"(mean {result['counters'][self.key]:g})")
        else:
            seen = "missing" if value is None else f"{value:g}"
        return f"{name}={seen}" + ("" if self.op == "context" else f" (want {self.op} {self.want:g})")


@dataclass(frozen=True)
class Gate:
    id: str
    title: str
    checks: list[Check]
    # The scenario did its work: without these the checks above describe a run that never happened.
    proof: list[Check] = field(default_factory=list)
    # Shown beside the verdict, never judged.
    context: list[Check] = field(default_factory=list)
    note: str = ""

    def judge(self, result: dict) -> tuple[str, str]:
        proofs = [(check, check.read(result)) for check in self.proof]
        values = [(check, check.read(result)) for check in self.checks]
        unread = any(value is None or value is VARIES for _, value in values + proofs)
        if unread or not all(check.holds(value) for check, value in proofs):
            verdict = "NO DATA"
        else:
            verdict = "PASS" if all(check.holds(value) for check, value in values) else "FAIL"
        return verdict, self.describe(result, values, proofs)

    def describe(self, result: dict, values: list, proofs: list) -> str:
        """`test: value (want ...), ...` per scenario: the judged values, then `proof:`, `context:` and the note."""
        def by_test(pairs: list) -> str:
            tests: dict[str, list[str]] = {}
            for check, value in pairs:
                tests.setdefault(check.key.partition("/")[0], []).append(check.show(value, result))
            return "; ".join(f"{test}: " + ", ".join(shown) for test, shown in tests.items())
        parts = [by_test(values)]
        if proofs:
            parts.append("proof: " + by_test(proofs))
        if self.context:
            parts.append("context: " + by_test([(check, result["counters"].get(check.key)) for check in self.context]))
        if self.note:
            parts.append("note: " + self.note)
        return "; ".join(parts)


def c(test: str, name: str, op: str, want: float) -> Check:
    return Check(f"{test}/{name}", op, want)


def m(test: str, metric: str, op: str, want: float) -> Check:
    return Check(f"{test}/{metric}", op, want, metric=True)


def ctx(test: str, name: str) -> Check:
    return Check(f"{test}/{name}", "context", 0)


FIVE_ATTACHED = [c(UPLOAD, "upload.attached", "==", 5), c(UPLOAD, "upload.puts", "==", 5), c(UPLOAD, "upload.failures", "==", 0)]


def committed_save(test: str) -> list[Check]:
    return [c(test, "save.saved", "==", 1), c(test, "save.editor.commits", ">=", 1), c(test, "reopen.opened", "==", 1)]


def no_source_work(test: str) -> list[Check]:
    return [c(test, f"{span}.{name}", "==", 0) for span in ("save", "close", "reopen") for name in ("source.download", "sha256.files")]


GATES = [
    Gate("A1", "thumbnail shown while the exporter is blocked",
         [c(UPLOAD_BLOCKED_EXPORT, "thumb.whileExportBlocked", "==", 1)],
         [c(UPLOAD_BLOCKED_EXPORT, "export.blockedMs", ">=", 1000), c(UPLOAD_BLOCKED_EXPORT, "upload.attached", "==", 5)],
         note="bench picks are not Photos assets; passing needs the fix PR's thumbnail-provider seam (see docstring)"),
    Gate("A2", "untick inside 500 ms leaves 0 requests and 0 tmp files; export starts with no fixed delay",
         [c(UPLOAD_UNTICK, "untick.requests", "==", 0), c(UPLOAD_UNTICK, "untick.tmpFiles", "==", 0),
          c(UPLOAD_UNTICK, "export.startDelayMs", "<", 100)],
         [c(UPLOAD_UNTICK, "untick.afterMs", "<", 500), c(UPLOAD_UNTICK, "upload.attached", "==", 4)]),
    Gate("A3", "0 bytes rehashed after the Photos export for Photos picks",
         [c(UPLOAD, "sha256.pickBytes", "==", 0)], FIVE_ATTACHED,
         note="consumer side only; the real exporter's streaming hash needs the A3 PR's own check (see docstring)"),
    Gate("A4", "other clips' proxy transcodes start while the first reservation waits for the server",
         [c(UPLOAD_RESERVE, "reserve.overlappingTranscodes", ">=", 1)],
         [c(UPLOAD_RESERVE, "reserve.delayMs", ">=", 1000), c(UPLOAD_RESERVE, "upload.attached", "==", 5),
          c(UPLOAD_RESERVE, "upload.purpose.analysisProxy", "==", 5)],
         [ctx(UPLOAD_RESERVE, "gate.proxy.duringReserve"), ctx(UPLOAD_RESERVE, "upload.proxyTranscode.started")]),
    Gate("A5", "0 project reads before an attach",
         [c(UPLOAD, "upload.attach.preRead", "==", 0)], FIVE_ATTACHED,
         [ctx(UPLOAD, "upload.fullReads"), ctx(UPLOAD, "net_GET_/creation-threads/:id")]),
    Gate("A7", "with the first PUT held, Send is enabled; 0 turn POSTs before the last attach, exactly 1 after; "
         "the held message shows its own note, never \"Message not confirmed\"",
         [c(UPLOAD_PUT_BLOCKED, "send.enabledWhilePutBlocked", "==", 1),
          c(UPLOAD_PUT_BLOCKED, "upload.turns.beforeLastAttach", "==", 0),
          c(UPLOAD_PUT_BLOCKED, "upload.turns.afterLastAttach", "==", 1),
          c(UPLOAD_PUT_BLOCKED, "send.unconfirmedWhileHeld", "==", 0)],
         [c(UPLOAD_PUT_BLOCKED, "put.holdMs", ">=", 1000), c(UPLOAD_PUT_BLOCKED, "send.readWhilePutHeld", "==", 1),
          c(UPLOAD_PUT_BLOCKED, "upload.attached", "==", 5), c(UPLOAD_PUT_BLOCKED, "send.heldNoteShown", "==", 1)]),
    Gate("B1", "0 source downloads and 0 file hashes across Save, close and reopen (downloaded sources)",
         no_source_work(SAVE),
         committed_save(SAVE) + [c(SAVE, "open.source.download", ">=", 1), c(SAVE, "open.sha256.files", ">=", 1)]),
    Gate("B1L", "0 source downloads and 0 file hashes across Save, close and reopen (originals on the phone)",
         no_source_work(SAVE_LOCAL),
         committed_save(SAVE_LOCAL) + [c(SAVE_LOCAL, "open.sha256.files", ">=", 1),
                                       c(SAVE_LOCAL, "open.fixture.localOriginal.failed", "==", 0)]),
    Gate("B2", "editor.preview.build == 0 and the preparing label never shown across a text-only Save and close",
         [c(SAVE, f"{span}.{name}", "==", 0) for span in ("save", "close") for name in ("editor.preview.build", "editor.preparingLabel.shown")],
         committed_save(SAVE) + [c(SAVE, "open.editor.preview.build", ">=", 1)]),
    Gate("B3", "the preview planner keeps today's in-place/rebuild split: a caption edit stays in place, a trim and a reorder rebuild once",
         [c(EDIT_TEXT, "editor.preview.inPlace", "==", 1), c(EDIT_TEXT, "editor.preview.inPlaceRefused", "==", 0),
          c(EDIT_TEXT, "editor.preview.rebuilt", "==", 0)]
         + [c(test, name, "==", want) for test in (EDIT_TRIM, EDIT_REORDER)
            for name, want in (("editor.preview.inPlace", 0), ("editor.preview.inPlaceRefused", 1), ("editor.preview.rebuilt", 1))]
         + [c(test, "editor.preview.build", "==", 0) for test in (EDIT_TEXT, EDIT_TRIM, EDIT_REORDER)],
         [c(test, "editor.frame.admitted", ">=", 1) for test in (EDIT_TEXT, EDIT_TRIM, EDIT_REORDER)],
         note="behaviour-preserving: passes on the baseline by construction; per-reason identity is the planner's table test"),
    Gate("B4", "0 requests between the reopen tap and its first frame",
         [c(REOPEN, "editor.requestsBeforeFrame", "==", 0)],
         [c(REOPEN, "editor.frames", ">=", 1), c(REOPEN, "editor.firstLoadReads", ">=", 1)],
         [ctx(REOPEN, "editor.hashesBeforeFrame")]),
    Gate("C1", "capabilities delayed 10 s: transcript rows within 1 s, recovery view never shown; gallery rows before the list response",
         [m(LAUNCH, "Duration (launch.toPixels)", "<=", 1.0), c(LAUNCH, "workspace.recovery.shown", "==", 0),
          c(GALLERY, "gallery.rowsBeforeList", "==", 1)],
         [c(LAUNCH, "transcript.shown", "==", 1), c(LAUNCH, "capabilities.delayMs", ">=", 10000),
          c(LAUNCH, "net_GET_/creation-threads/capabilities", ">=", 1),
          c(GALLERY, "gallery.rows.shown", "==", 1), c(GALLERY, "gallery.listDelayMs", ">=", 1000)]),
    Gate("C2G", "0 gallery image fetches on reopen and after a relaunch",
         [c(IMAGES, "gallery.reopen.imageFetches", "==", 0), c(IMAGES, "gallery.relaunch.imageFetches", "==", 0)],
         [c(IMAGES, "gallery.first.imageFetches", ">=", 1)]),
    Gate("C2C", "0 chat thumbnail fetches when a chat is opened again",
         [c(IMAGES, "chat.reopen.imageFetches", "==", 0)],
         [c(IMAGES, "chat.first.mediaRows", ">=", 1), c(IMAGES, "chat.first.imageFetches", ">=", 1)]),
    Gate("C3", "a delta that brings events is the only request: 0 projection, approval or draft-head reads after it",
         [c(DELTA, "delta.followReads", "<=", 0)],
         [c(DELTA, "delta.eventful", ">=", 1), c(DELTA, "delta.approvalReady", "==", 1),
          c(DELTA, "delta.projectionCurrent", "==", 1),
          # Negative control: offered but not carried, the separate reads still happen and still land.
          c(DELTA_OMITTED, "delta.followReads", ">=", 1), c(DELTA_OMITTED, "delta.approvalReady", "==", 1),
          c(DELTA_OMITTED, "delta.projectionCurrent", "==", 1)],
         note="chat with the editor closed; with it open the draft head's editor-variant read still follows (not carried)"),
] + [
    # R1:<test>, one row per scenario, each requirable on its own.
    Gate(f"R1:{test}", f"main.stalls250 == 0 ({scope})", [c(test, "main.stalls250", "==", 0)])
    for test, scope in STALL_SCOPE.items()
]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("result", help="a bench result JSON (test-results/ios/bench/<label>-<sha>-<dest>.json)")
    parser.add_argument("--require", default="", help="comma-separated gate ids that must pass, e.g. A5,B2,R1:testEditTextToFrame (R1 = every R1 row)")
    args = parser.parse_args()
    result = json.loads(Path(args.result).read_text())
    known = {gate.id.upper(): gate.id for gate in GATES}
    required: set[str] = set()
    for name in filter(None, (part.strip().upper() for part in args.require.split(","))):
        if name == "R1":
            required |= {gate.id for gate in GATES if gate.id.startswith("R1:")}
        elif name in known:
            required.add(known[name])
        else:
            parser.error("unknown gate id: " + name)

    print(f"Zero-wait gates for **{result['label']}** ({result['sha']}, {result['dest']})\n")
    print("The stall probe starts at the chat workspace's onAppear; each R1 row says what its count covers.\n")
    print("| gate | verdict | what it wants | observed |")
    print("|---|---|---|---|")
    failed = []
    for gate in GATES:
        verdict, detail = gate.judge(result)
        print(f"| {gate.id} | {verdict} | {gate.title} | {detail} |")
        if gate.id in required and verdict != "PASS":
            failed.append(f"{gate.id} ({verdict})")
    if failed:
        print("\nRequired gates not passing: " + ", ".join(failed), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
