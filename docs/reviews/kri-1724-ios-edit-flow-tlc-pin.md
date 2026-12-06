# KRI-1724 follow-up: ios_edit_flow TLC pin

`formal/ios_edit_flow/verify.py` (used by `make verify-phone-render`, `make verify-converge`,
`verify_split_persistence.py` and `verify_saved_receipt.py`) pinned the v1.8.0
`tla2tools.jar` at `fc6878c6…`. v1.8.0 is tlaplus's rolling prerelease: the jar under that
URL is rebuilt and re-uploaded (on 2026-12-05 it was `05d74114…`, `Version
2026.12.03.193208`), so the download failed the checksum and none of these checks could run.
`formal/kria_turns` moved to v1.7.4 for the same reason in #2692; this does the same here.

## The pin

Same jar and provenance as `formal/kria_turns` (#2692, `docs/reviews/kri-1724-tlc-pin.md`):
official tlaplus release v1.7.4 (not a prerelease), `tla2tools.jar` 2,274,532 bytes,
uploaded 2024-08-08 and never replaced, SHA-256
`936a262061c914694dfd669a543be24573c45d5aa0ff20a8b96b23d01e050e88`; its SHA-1 matches the
one in the v1.7.4 release notes (`bee4a54f…`); the manifest says `X-Git-Tag: v1.7.4`, and
TLC prints `Version 2.19 of 08 August 2024`. The checksum check is still a hard exit. The
message now names the fix: delete the jar when it is this checkout's own cache, otherwise
set `TLA2TOOLS` (a shared jar is never suggested for deletion).

## What v1.7.4 needed in verify.py

TLC v1.7.4 reports a broken liveness rule as `Error: Temporal properties were violated.`
without naming it; the v1.8.0 build says `Temporal property AttentionHasWayOut was
violated.`. `verify.py` read only the named form, so on v1.7.4 every liveness run that
should break (the `before` history and the liveness teeth) ended in `TLC did not finish`.
`tlc()` now also reads the unnamed form:

- one `PROPERTY` in the run: the violation is that rule (TLC checks only the run's
  `PROPERTY` lines for temporal violations; `-deadlock` is off, invariants are reported by
  name in both versions);
- several: no rule name is reported (`one of [...]`), so a run that expects a particular
  rule to break cannot pass on another rule's violation, and a run expected to hold still
  fails.

Every run that expects a break checks one rule, so nothing loses precision.

## Runs (2026-12-05, commit `52e4a0c5f` on `origin/main` `1d0d58abc`, Temurin JRE 21.0.8, 12 workers)

From a clean `.dev`, with the real pin (the scripts downloaded the v1.7.4 jar themselves):

| Command | Result |
| --- | --- |
| `python3 formal/ios_edit_flow/verify.py --full` | saved receipt PASS; happy path; all 33 model runs hold (20 default, 13 `--full`); `PhoneRenderBefore.tla` breaks all 5 history rules (3 of them liveness); all 33 teeth caught; `PASS (no residual findings) with DRIFT to review`, exit 3 |
| `python3 formal/ios_edit_flow/verify_converge.py` | spec holds (7 rules, 50,220 states); all 6 controls fail as meant, including the 2 liveness ones; PASS with drift, exit 3 |
| `python3 formal/ios_edit_flow/verify_split_persistence.py` | exit 1 before TLC: 11 files no longer match its reviewed source map (`5b46bc1ea`), already so on `origin/main` |
| its TLC part, source gate skipped in a scratch wrapper | 11 invariants hold (46,824 states); 15 mutations caught; 14 reachability controls reached |

Then the same steps on the current v1.8.0 jar (`05d74114…`, accepted in a scratch wrapper
only; the committed pin is untouched) for comparison: every run has the same verdict, every
run expected to hold explored the same number of distinct states (e.g. `builds-stop-rollback-save`
40,105,703; `live-save-stop` 676,706), the same 33 teeth are caught, and the same drift is
reported. Total TLC time 3,107 s on v1.7.4 vs 3,274 s on v1.8.0.

Before the parser change, the first v1.7.4 run passed every model run and stopped at
`before-AttentionHasWayOut` with `TLC did not finish`; `converge` stopped at its
`reads-never-start` control the same way.

A wrong jar is still refused (exit 1): `TLA2TOOLS` at the v1.8.0 jar prints `sha256
05d74114… is not TLC v1.7.4 (936a2620…); set TLA2TOOLS to the jar from …`, and the same jar
in `.dev/formal-ios-edit-flow` prints `… delete it to download …`.

## Left as is

- The drift itself: 63 functions changed since `coverage.json`'s `b12bed356`, 2 since
  `converge-source-map.json`, 11 split-persistence files. Identical on both versions; the
  model was not re-read against them here.
- `live-save-stop` (`--full`) takes about 840 s on this machine on both versions, close to
  the 900 s `TLC_TIMEOUT`. It is not a v1.7.4 slowdown.
- `findings.md` keeps its 28 October note about the old v1.8.0 pin as history; a dated note
  below it points here.
