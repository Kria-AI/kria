#!/usr/bin/env bash

set -euo pipefail

REPO_ROOT="$(git rev-parse --show-toplevel)"
IOS_ROOT="$REPO_ROOT/src/apps/ios"
DERIVED_DATA="$IOS_ROOT/.derived-data"
MODE="${KRIA_IOS_TEST_MODE:-full}"
UI_RECEIPT="$DERIVED_DATA/.ci-ui-build"
case "$MODE" in
  full|unit|prepare-ui|ui|boot|repeat|isolated) ;;
  *) echo "Unknown KRIA_IOS_TEST_MODE: $MODE" >&2; exit 2 ;;
esac

# KRI-1861: `repeat` builds like `unit`, then runs only the named unit tests KRIA_IOS_REPEAT_COUNT times each, with no
# retry and no stop at the first failure, and reports each test's pass rate. Checked before the build, so a bad
# selection costs seconds, and the names never reach the shell as code.
REPEAT_FILTERS=()
if [[ "$MODE" == "repeat" ]]; then
  REPEAT_COUNT="${KRIA_IOS_REPEAT_COUNT:-20}"
  if [[ ! "$REPEAT_COUNT" =~ ^[0-9]+$ ]] || (( 10#$REPEAT_COUNT < 1 || 10#$REPEAT_COUNT > 100 )); then
    echo "KRIA_IOS_REPEAT_COUNT must be 1 to 100, got '$REPEAT_COUNT'" >&2; exit 2
  fi
  REPEAT_IDS="${KRIA_IOS_REPEAT_TESTS:-}"
  set -f  # split on commas and spaces, never expand a name as a file pattern
  for test_id in ${REPEAT_IDS//,/ }; do
    if [[ ! "$test_id" =~ ^KriaTests/[A-Za-z0-9_]+(/[A-Za-z0-9_]+)?$ ]]; then
      echo "Not a unit test id (KriaTests/<Class>[/<method>]): '$test_id'" >&2; exit 2
    fi
    REPEAT_FILTERS+=("-only-testing:$test_id")
  done
  set +f
  [[ ${#REPEAT_FILTERS[@]} -gt 0 ]] || { echo "KRIA_IOS_REPEAT_TESTS names no test" >&2; exit 2; }
fi

select_simulator() {
  xcrun simctl list devices available -j | /usr/bin/python3 -c '
import json
import os
import sys

requested = os.environ.get("KRIA_SIMULATOR_ID", "")
payload = json.load(sys.stdin)
for runtime, devices in reversed(list(payload.get("devices", {}).items())):
    if "iOS" not in runtime:
        continue
    for device in devices:
        if device.get("isAvailable") and device.get("name", "").startswith("iPhone"):
            if requested and device["udid"] != requested:
                continue
            print(device["udid"])
            raise SystemExit(0)
raise SystemExit("Requested iPhone simulator is unavailable" if requested else "No available iPhone simulator found")
'
}

# CI starts this in the background at job start. A fresh runner's first simctl
# call took ~60s and the boot ~65s; run later, both competed with xcodebuild
# startup and compilation. The build phase selects the same device and its
# `bootstatus -b` waits for (or performs) the boot, so this is only a head start.
if [[ "$MODE" == "boot" ]]; then
  SIMULATOR_ID="$(select_simulator)"
  xcrun simctl boot "$SIMULATOR_ID" || echo "Early boot of $SIMULATOR_ID did not start; verify.sh boots it later" >&2
  exit 0
fi

if [[ "$MODE" == "isolated" ]]; then
  # Xcode can build for the simulator SDK while CoreSimulator finds our device.
  select_simulator | python3 "$REPO_ROOT/scripts/ios/focused_units.py" run
  exit 0
fi

# Each invocation keeps independent bundles/logs, including failed runs.
RESULT_ROOT="$REPO_ROOT/test-results/ios"
mkdir -p "$RESULT_ROOT"
RESULT_DIR="$(mktemp -d "$RESULT_ROOT/$MODE.XXXXXX")"

timed() {
  local phase="$1" started=$SECONDS status=0
  shift
  "$@" || status=$?
  local elapsed=$((SECONDS - started))
  printf '%s: %ss (exit %s)\n' "$phase" "$elapsed" "$status" | tee -a "$RESULT_DIR/timings.log"
  if [[ -n "${GITHUB_STEP_SUMMARY:-}" ]]; then
    printf -- '- %s: %ss (exit %s)\n' "$phase" "$elapsed" "$status" >> "$GITHUB_STEP_SUMMARY"
  fi
  return "$status"
}

run_ui() {
  local groups="$1" arguments label="$1"
  # KRIA_IOS_UI_SHARD=i/n runs one part of the selection; ui_tests.py applies
  # it to both the -only-testing filters and the verified coverage.
  [[ -n "${KRIA_IOS_UI_SHARD:-}" ]] && label="$groups, shard $KRIA_IOS_UI_SHARD"
  arguments="$(python3 "$REPO_ROOT/scripts/ios/ui_tests.py" args "$groups")" || return $?
  local filters=()
  while IFS= read -r argument; do filters+=("$argument"); done <<< "$arguments"
  [[ ${#filters[@]} -gt 0 ]] || return 2
  printf 'UI groups: %s\n%s\n' "$label" "$arguments" | tee "$RESULT_DIR/selection.log"
  # The serial UI suite flakes under simulator/runner contention. Retry inside
  # xcodebuild itself (fail-closed after 3 attempts total); ui_tests.py verify
  # reports any test that only passed on retry as flaky instead of hiding it.
  # Bound a stalled UI test so its retries and shard coverage report finish
  # before the macOS job deadline instead of cancelling the release gate.
  # One slide-canvas test requests 300s for a slow Xcode idle wait; all other
  # tests retain the 180s default.
  local attempt=(
    "${COMMON_ARGS[@]}"
    -destination "platform=iOS Simulator,id=$SIMULATOR_ID"
    -parallel-testing-enabled NO
    -test-timeouts-enabled YES
    -default-test-execution-time-allowance 180
    -maximum-test-execution-time-allowance 300
    -retry-tests-on-failure -test-iterations 3
  )
  local xcodebuild_status=0 ui_started
  ui_started="$(date '+%Y-%m-%d %H:%M:%S')"
  timed "UI execution ($label)" xcodebuild "${attempt[@]}" "${filters[@]}" \
    -resultBundlePath "$RESULT_DIR/ui.xcresult" test-without-building 2>&1 | tee "$RESULT_DIR/ui.log" \
    || xcodebuild_status=$?
  # xcodebuild restarts the runner after a test runs past its allowance and never
  # retries that test, so one stall turned a whole shard red. Each such test gets
  # one more run with the same settings; any other failure stays failed (KRI-1379).
  local overruns=""
  local rerun_status=0
  local verify_bundles=("$RESULT_DIR/ui.xcresult")
  if [[ "$xcodebuild_status" -ne 0 && -e "$RESULT_DIR/ui.xcresult" ]]; then
    overruns="$(python3 "$REPO_ROOT/scripts/ios/ui_tests.py" overruns "$groups" "$RESULT_DIR/ui.xcresult")" \
      || overruns=""
  fi
  if [[ -n "$overruns" ]]; then
    local rerun_filters=()
    while IFS= read -r argument; do rerun_filters+=("$argument"); done <<< "$overruns"
    printf 'Rerunning tests that ran past the time allowance:\n%s\n' "$overruns" | tee -a "$RESULT_DIR/selection.log"
    timed "UI rerun past the time allowance ($label)" xcodebuild "${attempt[@]}" "${rerun_filters[@]}" \
      -resultBundlePath "$RESULT_DIR/ui-rerun.xcresult" test-without-building 2>&1 | tee "$RESULT_DIR/ui-rerun.log" \
      || rerun_status=$?
    if [[ -e "$RESULT_DIR/ui-rerun.xcresult" ]]; then
      verify_bundles+=("$RESULT_DIR/ui-rerun.xcresult")
    else
      rerun_status=1
    fi
  fi
  # The app's own record of what Create this video and Stop did with each tap
  # (KRI-1636). The simulator's log outlives the test run, so read it afterwards.
  xcrun simctl spawn "$SIMULATOR_ID" log show --start "$ui_started" --style compact \
    --predicate 'subsystem == "com.kria.app" AND category == "creation-action"' \
    > "$RESULT_DIR/creation-action.log" 2>&1 || true
  printf 'creation-action log (%s lines):\n' "$(wc -l < "$RESULT_DIR/creation-action.log" | tr -d ' ')"
  head -n 300 "$RESULT_DIR/creation-action.log" || true
  # Always verify when a result bundle exists, even after a red xcodebuild, so
  # the coverage line and flaky report are produced on exactly the runs where
  # they matter. Without this, `set -e` would abort the function on the line
  # above and verify (and its diagnostics) would never run on a red UI phase.
  local verify_status=0
  if [[ -e "$RESULT_DIR/ui.xcresult" ]]; then
    python3 "$REPO_ROOT/scripts/ios/ui_tests.py" verify "$groups" "${verify_bundles[@]}" \
      | tee -a "$RESULT_DIR/selection.log" || verify_status=$?
  else
    verify_status=1
  fi
  # Report only. A "60 s wait" is XCTest giving up on seeing the app go idle before a tap. The known cause is
  # Core Animation reporting a start twice for an animation whose layer is already freed, and stopping it once.
  # In UI-test launches the app drops that second start (UITestAnimationStartGuard) and the test bundle prints
  # a line each time; "waits avoided" is drops minus the few whose second stop did come (KRI-1604).
  local idle_waits guard_drops guard_stops guard_missed
  idle_waits="$(cat "$RESULT_DIR"/ui*.log 2>/dev/null | grep -c "App animations complete notification not received" || true)"
  guard_drops="$(cat "$RESULT_DIR"/ui*.log 2>/dev/null | grep -c "ANIMATION-GUARD dropped a second start" || true)"
  guard_stops="$(cat "$RESULT_DIR"/ui*.log 2>/dev/null | grep -c "ANIMATION-GUARD the stop for a dropped start" || true)"
  guard_missed="$(cat "$RESULT_DIR"/ui*.log 2>/dev/null | grep -c "ANIMATION-GUARD missed one" || true)"
  echo "UI idle ($label): ${idle_waits:-0} waits of 60 s for the app to go idle; guard dropped ${guard_drops:-0} second starts on freed layers, ${guard_stops:-0} of them got a stop later; ${guard_missed:-0} starts never stopped that the guard did not catch" \
    | tee -a "$RESULT_DIR/selection.log"
  # Surfaced like a test that passed only on retry: an annotation and a job-summary line, never a red by itself.
  if [[ "${idle_waits:-0}" -gt 0 || "${guard_missed:-0}" -gt 0 ]]; then
    echo "::warning title=UI test waited 60 s for the app to go idle::$label: ${idle_waits:-0} waits; ${guard_missed:-0} animation starts never stopped that the guard did not catch. Find the cause, do not retry (docs/runbooks/ios-development.md, KRI-1604)."
    if [[ -n "${GITHUB_STEP_SUMMARY:-}" ]]; then
      {
        echo "## UI tests that waited 60 s for the app to go idle"
        echo
        echo "- $label: ${idle_waits:-0} waits; ${guard_missed:-0} animation starts never stopped that the guard did not catch. Each needs a cause, not a retry (KRI-1604)."
      } >> "$GITHUB_STEP_SUMMARY" || true
    fi
  fi
  # Fail-closed: both signals must be green for the phase to pass. A clean rerun
  # of every overrun replaces only the first run's exit status; verify still
  # requires every other selected test to have passed.
  if [[ "$xcodebuild_status" -ne 0 ]] && [[ -z "$overruns" || "$rerun_status" -ne 0 ]]; then
    return "$xcodebuild_status"
  fi
  return "$verify_status"
}

COMMON_ARGS=(
  -project Kria.xcodeproj
  -scheme Kria
  -skipPackagePluginValidation
  -derivedDataPath "$DERIVED_DATA"
  CODE_SIGNING_ALLOWED=NO
)

# CI's UI phase reuses exactly the app/test build that already passed unit tests.
# Keep the receipt outside cached Build data so a cache hit cannot authorize it.
if [[ "$MODE" == "ui" ]]; then
  [[ -f "$UI_RECEIPT" ]] || { echo "Run prepare-ui successfully before ui" >&2; exit 2; }
  SIMULATOR_ID="$(sed -n '1p' "$UI_RECEIPT")"
  BUILT_INPUTS="$(sed -n '2p' "$UI_RECEIPT")"
  CURRENT_INPUTS="$(python3 "$REPO_ROOT/scripts/ios/cache-inputs.py" fingerprint)"
  [[ -n "$SIMULATOR_ID" && "$BUILT_INPUTS" == "$CURRENT_INPUTS" ]] || {
    echo "iOS inputs changed after build; run prepare-ui again" >&2; exit 2;
  }
  rm "$UI_RECEIPT"
  cd "$IOS_ROOT"
  run_ui "${KRIA_IOS_UI_GROUPS-}"
  exit 0
fi

rm -f "$UI_RECEIPT"

"$REPO_ROOT/scripts/ios/generate-project.sh"

if [[ "${KRIA_RESTORE_INPUT_TIMES:-0}" == "1" ]]; then
  python3 "$REPO_ROOT/scripts/ios/cache-inputs.py" restore
fi

cd "$IOS_ROOT"

assert_api_base_url() {
  local configuration="$1"
  local expected="$2"
  local actual
  actual="$({
    xcodebuild \
      -project Kria.xcodeproj \
      -scheme Kria \
      -derivedDataPath "$DERIVED_DATA" \
      -skipPackagePluginValidation \
      -configuration "$configuration" \
      -showBuildSettings 2>"$RESULT_DIR/$configuration-build-settings.log"
  } | awk -F ' = ' '/^[[:space:]]*API_BASE_URL = / && !seen { print $2; seen=1 }')" || return $?
  if [[ "$expected" == "valid-url" ]]; then
    # Local.xcconfig may intentionally point Debug at another development host.
    # Still reject the truncated `http:` value that made every chat request fail.
    if [[ ! "$actual" =~ ^https?://[^/[:space:]]+ ]]; then
      echo "Expected $configuration to resolve a complete HTTP(S) API URL, got ${actual:-<unset>}" >&2
      return 1
    fi
    return
  fi
  if [[ "$actual" != "$expected" ]]; then
    echo "Expected $configuration API_BASE_URL=$expected, got ${actual:-<unset>}" >&2
    return 1
  fi
}

# In xcconfig files, an unescaped // starts a comment and silently truncates
# https:// URLs to https:. Pin the resolved build setting, not just the source.
timed "Debug build settings" assert_api_base_url Debug "valid-url"
timed "Staging build settings" assert_api_base_url Staging "https://staging.usekria.com"
timed "Release build settings" assert_api_base_url Release "https://nova-video.fly.dev"


if [[ "${KRIA_SKIP_SIMULATOR_TESTS:-0}" == "1" ]]; then
  xcodebuild "${COMMON_ARGS[@]}" -destination "generic/platform=iOS Simulator" build
  echo "Skipping simulator tests because KRIA_SKIP_SIMULATOR_TESTS=1"
  exit 0
fi

SIMULATOR_ID="$(select_simulator)"
printf '%s\n' "$SIMULATOR_ID" > "$RESULT_ROOT/simulator-id.txt"

DESTINATION="platform=iOS Simulator,id=$SIMULATOR_ID"

# Boot during compilation instead of paying for startup after the build.
# Runs simctl in the background so the timed shell can forward cancellation.
simctl_wait() {
  local child status=0
  xcrun simctl "$@" &
  child=$!
  trap 'kill "$child" 2>/dev/null || true; wait "$child" 2>/dev/null || true; exit 143' TERM
  wait "$child" || status=$?
  trap - TERM
  return "$status"
}

# True while the selected device is booted or mid-boot (simctl reports both as
# "Booted" once the boot request is accepted).
simulator_boot_in_progress() {
  xcrun simctl list devices -j | /usr/bin/python3 -c '
import json
import sys

udid = sys.argv[1]
payload = json.load(sys.stdin)
for devices in payload.get("devices", {}).values():
    for device in devices:
        if device.get("udid") == udid:
            raise SystemExit(0 if device.get("state") in {"Booted", "Booting"} else 1)
raise SystemExit(1)
' "$SIMULATOR_ID"
}

boot_simulator() {
  local status=0
  simctl_wait bootstatus "$SIMULATOR_ID" -b || status=$?
  if [[ "$status" -ne 0 ]] && simulator_boot_in_progress; then
    # CI's head start (KRIA_IOS_TEST_MODE=boot) may still be booting this
    # device. `bootstatus -b` then races it: it sees a device that is not yet
    # finished, issues its own boot, and simctl refuses with SimError 405
    # "Unable to boot device in current state: Booted" (exit 149; first seen
    # on PR #1183 right after #1181 added the head start). A plain
    # `bootstatus` only monitors the boot already under way, so wait on that
    # instead of failing a green build. A device that is not booting at all
    # keeps the original failure.
    echo "bootstatus -b lost the race with the early boot (exit $status); waiting for it" >&2
    status=0
    simctl_wait bootstatus "$SIMULATOR_ID" || status=$?
  fi
  if [[ "$status" -eq 0 ]]; then
    # A new simulator shows iOS's "slide to type" tip the first time a keyboard
    # is used. When it arrives while XCTest is typing, the text reaches the
    # field seconds after typeText returns and a test that reads it at once
    # fails (KRI-1604; hosted: tip left alone missed 1 read in 8 and showed the
    # tip 8 times in 8, marked as shown 0 in 7 and no tip). The tip is the
    # simulator's, not the app's. Guard: SimulatorKeyboardTipTests.
    xcrun simctl spawn "$SIMULATOR_ID" defaults write com.apple.keyboard.preferences \
      DidShowContinuousPathIntroduction -bool true || status=$?
  fi
  return "$status"
}
timed "Simulator readiness (overlaps compilation)" boot_simulator > "$RESULT_DIR/simulator.log" 2>&1 &
BOOT_PID=$!
trap 'kill "$BOOT_PID" 2>/dev/null || true; wait "$BOOT_PID" 2>/dev/null || true' EXIT

# Filter out UI execution for the fast phase while retaining any other test
# targets. prepare-ui builds the full scheme once for the following UI step.
BUILD_TEST_ARGS=("${COMMON_ARGS[@]}" -destination "$DESTINATION")
RUN_TEST_ARGS=("${COMMON_ARGS[@]}" -destination "$DESTINATION" -parallel-testing-enabled NO)
if [[ "$MODE" == "unit" || "$MODE" == "repeat" ]]; then
  BUILD_TEST_ARGS+=(-skip-testing:KriaUITests)
fi
RUN_TEST_ARGS+=(-skip-testing:KriaUITests)
# PRs run only the slow unit tests in the test files they change, plus the critical
# ones (render_evidence.py); main pushes and nightly run them all. Unset, "all"
# or an unreadable value skips nothing.
if [[ -n "${KRIA_IOS_SLOW_PROOFS:-}" && "${KRIA_IOS_SLOW_PROOFS}" != "all" ]]; then
  SLOW_SKIPS=0
  while IFS= read -r argument; do RUN_TEST_ARGS+=("$argument"); SLOW_SKIPS=$((SLOW_SKIPS + 1)); done \
    < <(python3 "$REPO_ROOT/scripts/ios/render_evidence.py" skip-args)
  echo "Skipping $SLOW_SKIPS slow unit proofs this PR does not touch; main and nightly run them" | tee -a "$RESULT_DIR/timings.log"
fi
# Compilation takes 100-700 s even when the restored Xcode cache matches and no
# Swift changed. Print where the build's time went so that can be diagnosed.
BUILD_TEST_ARGS+=(-showBuildTimingSummary)
timed "Compilation" xcodebuild "${BUILD_TEST_ARGS[@]}" build-for-testing 2>&1 | tee "$RESULT_DIR/build.log"
# Diagnostic only: it runs after a successful build and reads the log, so it
# cannot change the build's result. No pipe, so nothing here can fail on a
# closed reader.
BUILD_TIMING="$(awk '
  /^Build Timing Summary/ { found = 1; next }
  found && /^\*\* / { exit }
  found && NF { print; if (++lines == 25) exit }
' "$RESULT_DIR/build.log")"
if [[ -n "$BUILD_TIMING" ]]; then
  printf 'Build timing summary:\n%s\n' "$BUILD_TIMING" | tee -a "$RESULT_DIR/timings.log"
  if [[ -n "${GITHUB_STEP_SUMMARY:-}" ]]; then
    printf '\n<details><summary>Build timing summary</summary>\n\n```\n%s\n```\n\n</details>\n' \
      "$BUILD_TIMING" >> "$GITHUB_STEP_SUMMARY"
  fi
fi
timed "Simulator wait after compilation" wait "$BOOT_PID"
trap - EXIT

# Keep UI execution serial: cloned parallel runners can miss drawer controls.
# Extra UI shards (main, long PR subsets) still compile every bundle but leave
# the unit phase to shard 1 on the same commit; the workflow gate requires every
# shard to pass.
if [[ "$MODE" == "repeat" ]]; then
  REPEAT_STATUS=0
  timed "Repeat execution ($REPEAT_COUNT iterations)" xcodebuild "${COMMON_ARGS[@]}" -destination "$DESTINATION" \
    -parallel-testing-enabled NO -test-iterations "$REPEAT_COUNT" "${REPEAT_FILTERS[@]}" \
    -resultBundlePath "$RESULT_DIR/repeat.xcresult" test-without-building 2>&1 | tee "$RESULT_DIR/repeat.log" \
    || REPEAT_STATUS=$?
  # One line per selected test or method: passes out of runs, and the run times. A name that matched no run fails.
  REPEAT_SUMMARY_STATUS=0
  python3 - "$RESULT_DIR/repeat.log" "${REPEAT_FILTERS[@]}" > "$RESULT_DIR/repeat-summary.md" <<'PY' || REPEAT_SUMMARY_STATUS=$?
import re, statistics, sys
log, selected = sys.argv[1], [arg.removeprefix("-only-testing:") for arg in sys.argv[2:]]
runs = {}
pattern = re.compile(r"Test Case '-\[KriaTests\.(\w+) (\w+)\]' (passed|failed) \((\d+(?:\.\d+)?) seconds\)")
for line in open(log, errors="replace"):
    match = pattern.search(line)
    if match:
        runs.setdefault(f"KriaTests/{match[1]}/{match[2]}", []).append((match[3] == "passed", float(match[4])))
print("## Repeated unit tests\n")
missing = False
for test in selected:
    matched = sorted(name for name in runs if name == test or name.startswith(test + "/"))
    if not matched:
        missing = True
        print(f"- {test}: 0 runs (no such test?)")
    for name in matched:
        passed = sum(ok for ok, _ in runs[name])
        seconds = [s for _, s in runs[name]]
        print(f"- {name}: {passed}/{len(runs[name])} passed "
              f"(min {min(seconds):.1f} s, median {statistics.median(seconds):.1f} s, max {max(seconds):.1f} s)")
sys.exit(1 if missing else 0)
PY
  cat "$RESULT_DIR/repeat-summary.md"
  if [[ -n "${GITHUB_STEP_SUMMARY:-}" ]]; then cat "$RESULT_DIR/repeat-summary.md" >> "$GITHUB_STEP_SUMMARY"; fi
  [[ "$REPEAT_STATUS" -eq 0 ]] || exit "$REPEAT_STATUS"
  exit "$REPEAT_SUMMARY_STATUS"
elif [[ "$MODE" == "prepare-ui" && "${KRIA_IOS_UNIT_TESTS:-1}" == "0" ]]; then
  echo "Unit execution skipped: another shard runs it for this commit" | tee "$RESULT_DIR/unit.log"
else
  timed "Unit execution (includes runner startup)" xcodebuild "${RUN_TEST_ARGS[@]}" \
    -resultBundlePath "$RESULT_DIR/unit.xcresult" test-without-building 2>&1 | tee "$RESULT_DIR/unit.log" \
    || UNIT_STATUS=$?
fi

write_ui_receipt() {
  mkdir -p "$DERIVED_DATA"
  CURRENT_INPUTS="$(python3 "$REPO_ROOT/scripts/ios/cache-inputs.py" fingerprint)"
  printf '%s\n%s\n' "$SIMULATOR_ID" "$CURRENT_INPUTS" > "$UI_RECEIPT"
}

# A red unit phase stops here, red. Only the nightly/manual regression opts in
# (KRIA_IOS_UI_AFTER_UNIT_FAILURE=1, ios.yml) to have this same build's UI tests
# run anyway, so one failing unit test cannot hide a whole shard of UI results.
if [[ "${UNIT_STATUS:-0}" -ne 0 ]]; then
  if [[ "$MODE" == "prepare-ui" && "${KRIA_IOS_UI_AFTER_UNIT_FAILURE:-0}" == "1" ]]; then
    write_ui_receipt
    echo "Unit tests failed (exit $UNIT_STATUS). This build's UI tests still run; this step stays red." >&2
  fi
  exit "$UNIT_STATUS"
fi

if [[ "$MODE" == "full" ]]; then
  run_ui full
fi

if [[ "$MODE" == "prepare-ui" ]]; then
  write_ui_receipt
fi
