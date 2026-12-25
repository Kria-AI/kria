# iOS simulator verification. Sourced by verify-kria. Bash 3.2.

IOS_DEVICE_TYPE="com.apple.CoreSimulator.SimDeviceType.iPhone-17"
IOS_RUNTIME="com.apple.CoreSimulator.SimRuntime.iOS-26-5"
IOS_BUNDLE_DEFAULT="com.kria.app.dev"

meta_get() {
  local dir="$1" key="$2" line
  [[ -f "$dir/meta.env" ]] || return 0
  line="$(grep -E "^${key}=" "$dir/meta.env" 2>/dev/null | tail -n 1 || true)"
  printf '%s' "${line#${key}=}"
}

ios_require_tools() {
  command -v xcodegen >/dev/null 2>&1 || die "xcodegen is required (expected /opt/homebrew/bin/xcodegen)"
  command -v xcodebuild >/dev/null 2>&1 || die "xcodebuild is required"
  command -v python3 >/dev/null 2>&1 || die "python3 is required"
  xcrun simctl help >/dev/null 2>&1 || die "xcrun simctl is required"
}

ios_device_json() {
  local udid="$1"
  xcrun simctl list devices -j | python3 -c '
import json, sys
udid = sys.argv[1]
data = json.load(sys.stdin)
for devices in data.get("devices", {}).values():
    for device in devices:
        if device.get("udid") == udid:
            print(device.get("name", ""))
            print(device.get("state", ""))
            sys.exit(0)
sys.exit(1)
' "$udid"
}

ios_assert_ours() {
  local udid="$1"
  local info name
  info="$(ios_device_json "$udid" || true)"
  name="$(printf '%s\n' "$info" | head -n 1)"
  [[ "$name" == verify-kria-* ]] || die "refusing to touch simulator ${udid} named '${name:-missing}'. Only verify-kria-* devices belong to this skill."
  printf '%s\n' "$info"
}

ios_shutdown_device() {
  local udid="$1"
  [[ -n "$udid" ]] || return 0
  local info state
  info="$(ios_assert_ours "$udid" 2>/dev/null || true)"
  [[ -n "$info" ]] || return 0
  state="$(printf '%s\n' "$info" | sed -n '2p')"
  if [[ "$state" == "Booted" ]]; then
    xcrun simctl shutdown "$udid" >/dev/null 2>&1 || true
  fi
}

ios_stop_record() {
  local dir="$1"
  local pidfile="$dir/record.pid"
  [[ -f "$pidfile" ]] || return 0
  local pid
  pid="$(cat "$pidfile" 2>/dev/null || true)"
  rm -f "$pidfile"
  [[ -n "$pid" ]] || return 0
  if kill -0 "$pid" 2>/dev/null; then
    kill -INT "$pid" 2>/dev/null || true
    local i
    for i in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15; do
      kill -0 "$pid" 2>/dev/null || return 0
      sleep 1
    done
    kill -TERM "$pid" 2>/dev/null || true
  fi
}

ios_stop() {
  local dir="$1"
  local udid
  udid="$(meta_get "$dir" SIM_UDID)"
  ios_stop_record "$dir"
  ios_stop_shots "$dir"
  if [[ -n "$udid" ]]; then
    local bundle
    bundle="$(meta_get "$dir" BUNDLE_ID)"
    [[ -n "$bundle" ]] && xcrun simctl terminate "$udid" "$bundle" >/dev/null 2>&1 || true
    ios_shutdown_device "$udid" || true
    local info name
    info="$(ios_device_json "$udid" 2>/dev/null || true)"
    name="$(printf '%s\n' "$info" | head -n 1)"
    if [[ "$name" == verify-kria-* ]]; then
      xcrun simctl delete "$udid" >/dev/null 2>&1 || true
      log "deleted simulator $name ($udid)"
    elif [[ -n "$name" ]]; then
      log "left simulator $name ($udid) in place"
    fi
  fi
  rm -rf "$dir/derived" "$dir/drive-derived"
}

cmd_ios_launch() {
  ios_require_tools
  local run_id dir name udid
  run_id="ios-$(date -u +%Y%m%dT%H%M%SZ)-$$"
  dir="$ROOT/runs/$run_id"
  name="verify-kria-${run_id}"
  mkdir -p "$dir/evidence" "$dir/logs" "$dir/derived" "$dir/drive-derived"
  printf '%s\n' "$run_id" > "$dir/run-id"
  write_meta "$dir" \
    "SURFACE=ios" \
    "RUN_ID=${run_id}" \
    "STATUS=starting" \
    "MODE=ios" \
    "SIM_UDID=" \
    "SIM_NAME=${name}" \
    "SIM_RUNTIME=${IOS_RUNTIME}" \
    "DEVICE_TYPE=${IOS_DEVICE_TYPE}" \
    "BUNDLE_ID=${IOS_BUNDLE_DEFAULT}" \
    "APP_PATH=" \
    "EVIDENCE=${dir}/evidence" \
    "DERIVED=${dir}/derived" \
    "CREATED_DB=0" \
    "DB_NAME=" \
    "API_REASON=ios-simulator"
  printf '%s\n' "$run_id" > "$CURRENT"

  log "creating simulator ${name}"
  udid="$(xcrun simctl create "$name" "$IOS_DEVICE_TYPE" "$IOS_RUNTIME")" || die "could not create ${name}. Check xcrun simctl list runtimes."
  udid="$(printf '%s' "$udid" | tr -d '[:space:]')"
  write_meta "$dir" \
    "SURFACE=ios" \
    "RUN_ID=${run_id}" \
    "STATUS=booting" \
    "MODE=ios" \
    "SIM_UDID=${udid}" \
    "SIM_NAME=${name}" \
    "SIM_RUNTIME=${IOS_RUNTIME}" \
    "DEVICE_TYPE=${IOS_DEVICE_TYPE}" \
    "BUNDLE_ID=${IOS_BUNDLE_DEFAULT}" \
    "APP_PATH=" \
    "EVIDENCE=${dir}/evidence" \
    "DERIVED=${dir}/derived" \
    "CREATED_DB=0" \
    "DB_NAME=" \
    "API_REASON=ios-simulator"
  ios_assert_ours "$udid" >/dev/null
  log "booting ${udid}"
  xcrun simctl boot "$udid" >/dev/null
  xcrun simctl bootstatus "$udid" -b

  log "generating Kria.xcodeproj"
  (cd "$REPO/src/apps/ios" && xcodegen generate --spec project.yml) >"$dir/logs/xcodegen-kria.log" 2>&1 \
    || die "xcodegen failed for Kria. See $dir/logs/xcodegen-kria.log"

  log "building Kria for the simulator (Debug, CODE_SIGNING_ALLOWED=NO). This is the long step."
  if ! xcodebuild \
      -project "$REPO/src/apps/ios/Kria.xcodeproj" \
      -scheme Kria \
      -configuration Debug \
      -destination "platform=iOS Simulator,id=${udid}" \
      -derivedDataPath "$dir/derived" \
      -skipPackagePluginValidation \
      CODE_SIGNING_ALLOWED=NO \
      build >"$dir/logs/build.log" 2>&1; then
    ios_shutdown_device "$udid" || true
    die "Kria build failed. See $dir/logs/build.log. Run: bash .cursor/skills/verify-kria/scripts/verify-kria ios-cleanup ${run_id}"
  fi

  local app bundle
  app="$dir/derived/Build/Products/Debug-iphonesimulator/Kria.app"
  [[ -d "$app" ]] || die "built app missing at $app"
  bundle="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleIdentifier' "$app/Info.plist")"
  [[ -n "$bundle" ]] || die "built app has no bundle id"
  log "installing ${bundle}"
  xcrun simctl install "$udid" "$app"
  local launch_out app_pid
  launch_out="$(xcrun simctl launch "$udid" "$bundle")"
  app_pid="${launch_out##* }"
  write_meta "$dir" \
    "SURFACE=ios" \
    "RUN_ID=${run_id}" \
    "STATUS=ready" \
    "MODE=ios" \
    "SIM_UDID=${udid}" \
    "SIM_NAME=${name}" \
    "SIM_RUNTIME=${IOS_RUNTIME}" \
    "DEVICE_TYPE=${IOS_DEVICE_TYPE}" \
    "BUNDLE_ID=${bundle}" \
    "APP_PATH=${app}" \
    "APP_PID=${app_pid}" \
    "EVIDENCE=${dir}/evidence" \
    "DERIVED=${dir}/derived" \
    "CREATED_DB=0" \
    "DB_NAME=" \
    "API_REASON=ios-simulator"
  log "ready run=${run_id} simulator=${udid} bundle=${bundle} evidence=${dir}/evidence"
  log "cold launch pid=${app_pid}. Doctor, then ios-drive. Cleanup deletes only this simulator."
}

cmd_ios_doctor() {
  local dir="${1:-}"
  if [[ -z "$dir" || ! -d "$dir" ]]; then
    dir="$(run_dir "${1:-}")"
  fi
  local run_id status udid name bundle app evidence ok info state installed running
  run_id="$(meta_get "$dir" RUN_ID)"
  status="$(meta_get "$dir" STATUS)"
  udid="$(meta_get "$dir" SIM_UDID)"
  name="$(meta_get "$dir" SIM_NAME)"
  bundle="$(meta_get "$dir" BUNDLE_ID)"
  app="$(meta_get "$dir" APP_PATH)"
  evidence="$(meta_get "$dir" EVIDENCE)"
  ok=1
  printf 'surface=ios\n'
  printf 'run_id=%s\n' "$run_id"
  printf 'status=%s\n' "${status:-missing}"
  printf 'evidence=%s\n' "$evidence"
  printf 'simulator_name=%s\n' "$name"
  printf 'simulator_udid=%s\n' "$udid"
  if [[ "$name" != verify-kria-* ]]; then
    printf 'simulator_owner=not-ours\n'
    ok=0
  else
    printf 'simulator_owner=verify-kria\n'
  fi
  info="$(ios_device_json "$udid" 2>/dev/null || true)"
  state="$(printf '%s\n' "$info" | sed -n '2p')"
  printf 'simulator_state=%s\n' "${state:-missing}"
  if [[ "$state" != "Booted" ]]; then
    ok=0
  fi
  if [[ -n "$udid" && -n "$bundle" ]] && xcrun simctl get_app_container "$udid" "$bundle" app >/dev/null 2>&1; then
    installed=yes
  else
    installed=no
    ok=0
  fi
  printf 'app_installed=%s\n' "$installed"
  printf 'bundle_id=%s\n' "$bundle"
  printf 'app_path=%s\n' "$app"
  running=unknown
  if [[ "$state" == "Booted" && -n "$bundle" ]]; then
    if xcrun simctl spawn "$udid" launchctl print system 2>/dev/null | grep -F "UIKitApplication:${bundle}" >/dev/null; then
      running=yes
    else
      running=no
    fi
  fi
  printf 'app_running=%s\n' "$running"
  printf 'doctor_ok=%s\n' "$ok"
  if [[ "$status" != "ready" ]]; then
    printf 'launch_status=not-ready\n'
    ok=0
  fi
  mkdir -p "$evidence"
  {
    printf 'surface=ios\nrun_id=%s\nsimulator_udid=%s\nsimulator_state=%s\napp_installed=%s\nbundle_id=%s\napp_running=%s\ndoctor_ok=%s\n' \
      "$run_id" "$udid" "${state:-missing}" "$installed" "$bundle" "$running" "$ok"
  } > "$evidence/doctor.txt"
  if [[ "$ok" != "1" ]]; then
    exit 1
  fi
}

ios_prepare_harness() {
  local dir="$1" udid="$2"
  local marker="$dir/drive-derived/.harness-built"
  local proj="$SCRIPT_DIR/../ios-harness/KriaSimDrive.xcodeproj"
  if [[ ! -d "$proj" ]]; then
    log "generating KriaSimDrive harness"
    (cd "$SCRIPT_DIR/../ios-harness" && xcodegen generate --spec project.yml) >"$dir/logs/xcodegen-harness.log" 2>&1 \
      || die "xcodegen failed for the drive harness. See $dir/logs/xcodegen-harness.log"
  fi
  if [[ -f "$marker" && "$(cat "$marker")" == "$udid" ]]; then
    return 0
  fi
  log "building the XCUITest drive harness"
  xcodebuild \
    -project "$SCRIPT_DIR/../ios-harness/KriaSimDrive.xcodeproj" \
    -scheme KriaSimDrive \
    -destination "platform=iOS Simulator,id=${udid}" \
    -derivedDataPath "$dir/drive-derived" \
    CODE_SIGNING_ALLOWED=NO \
    "KRIA_RUN_DIR=${dir}" \
    build-for-testing >"$dir/logs/harness-build.log" 2>&1 \
    || die "drive harness build failed. See $dir/logs/harness-build.log"
  printf '%s\n' "$udid" > "$marker"
}

ios_start_shots() {
  local udid="$1" evidence="$2" dir="$3"
  ios_stop_shots "$dir"
  rm -f "$evidence/.shot-request" "$evidence/.shots-stop"
  (
    while [[ ! -f "$evidence/.shots-stop" ]]; do
      if [[ -f "$evidence/.shot-request" ]]; then
        name="$(tr -d '[:space:]' < "$evidence/.shot-request" || true)"
        rm -f "$evidence/.shot-request"
        if [[ -n "$name" ]]; then
          xcrun simctl io "$udid" screenshot "$evidence/${name}.png" >/dev/null 2>>"$dir/logs/shots.err" \
            || xcrun simctl io "$udid" screenshot --display=internal "$evidence/${name}.png" >/dev/null 2>>"$dir/logs/shots.err" \
            || true
        fi
      else
        sleep 0.2
      fi
    done
  ) &
  echo $! > "$dir/shots.pid"
}

ios_stop_shots() {
  local dir="$1" evidence pid journey
  evidence="$(meta_get "$dir" EVIDENCE)"
  if [[ -d "$evidence" ]]; then
    touch "$evidence/.shots-stop" 2>/dev/null || true
    for journey in "$evidence"/*; do
      [[ -d "$journey" ]] || continue
      touch "$journey/.shots-stop" 2>/dev/null || true
    done
  fi
  if [[ -f "$dir/shots.pid" ]]; then
    pid="$(cat "$dir/shots.pid" 2>/dev/null || true)"
    rm -f "$dir/shots.pid"
    if [[ -n "$pid" ]]; then
      kill -TERM "$pid" 2>/dev/null || true
      wait "$pid" 2>/dev/null || true
    fi
  fi
}

ios_start_record() {
  local dir="$1" udid="$2" video="$3" journey="$4"
  ios_stop_record "$dir"
  mkdir -p "$(dirname "$video")"
  local err="$dir/logs/record-${journey}.err"
  : > "$err"
  xcrun simctl io "$udid" recordVideo --codec=h264 --force "$video" >"$dir/logs/record-${journey}.out" 2>"$err" &
  echo $! > "$dir/record.pid"
  local i started=0
  for i in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20; do
    if grep -q "Recording started" "$err" 2>/dev/null; then
      started=1
      break
    fi
    sleep 0.5
  done
  if [[ "$started" != "1" ]]; then
    ios_stop_record "$dir"
    : > "$err"
    xcrun simctl io "$udid" recordVideo --codec=h264 --display=internal --force "$video" >"$dir/logs/record-${journey}.out" 2>"$err" &
    echo $! > "$dir/record.pid"
    for i in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20; do
      if grep -q "Recording started" "$err" 2>/dev/null; then
        started=1
        break
      fi
      sleep 0.5
    done
  fi
  [[ "$started" == "1" ]] || die "simctl recordVideo did not start. See $err"
}

cmd_ios_drive() {
  local journey="${1:-}"
  [[ -n "$journey" ]] || die "usage: verify-kria ios-drive <sign-in|creation|template-mode|music|editor>"
  local spec="$SCRIPT_DIR/journeys/${journey}.json"
  [[ -f "$spec" ]] || die "unknown iOS journey: ${journey}. Expected $spec"
  local dir
  dir="$(run_dir "${2:-${VERIFY_KRIA_RUN_ID:-}}")"
  [[ "$(meta_get "$dir" SURFACE)" == "ios" ]] || die "current run is not an iOS run"
  cmd_ios_doctor "$dir"
  local udid bundle app evidence reinstall
  udid="$(meta_get "$dir" SIM_UDID)"
  bundle="$(meta_get "$dir" BUNDLE_ID)"
  app="$(meta_get "$dir" APP_PATH)"
  evidence="$(meta_get "$dir" EVIDENCE)/${journey}"
  mkdir -p "$evidence"
  reinstall="$(python3 -c 'import json,sys; print("yes" if json.load(open(sys.argv[1])).get("reinstall") else "no")' "$spec")"
  if [[ "$reinstall" == "yes" ]]; then
    log "reinstalling ${bundle} so Keychain and defaults are empty"
    xcrun simctl uninstall "$udid" "$bundle" >/dev/null 2>&1 || true
    xcrun simctl install "$udid" "$app"
  fi
  python3 - "$spec" "$udid" "$evidence" "$dir/current-drive.json" <<'PY'
import json, sys
spec, udid, evidence, dest = sys.argv[1:]
journey = json.load(open(spec))
out = {
    "udid": udid,
    "evidence": evidence,
    "bundle_id": journey.get("bundle_id", "com.kria.app.dev"),
    "launch_arguments": journey.get("launch_arguments", []),
    "launch_environment": journey.get("launch_environment", {}),
    "steps": journey["steps"],
    "success_verdict": journey.get("success_verdict", "passed"),
    "success_reason": journey.get("success_reason", ""),
    "note": journey.get("note", ""),
}
with open(dest, "w") as fh:
    json.dump(out, fh, indent=2)
    fh.write("\n")
PY
  ios_prepare_harness "$dir" "$udid"
  local video="$evidence/journey.mp4"
  ios_start_shots "$udid" "$evidence" "$dir"
  ios_start_record "$dir" "$udid" "$video" "$journey"
  log "driving ${journey}"
  local status=0
  xcodebuild \
    -project "$SCRIPT_DIR/../ios-harness/KriaSimDrive.xcodeproj" \
    -scheme KriaSimDrive \
    -destination "platform=iOS Simulator,id=${udid}" \
    -derivedDataPath "$dir/drive-derived" \
    -parallel-testing-enabled NO \
    -test-timeouts-enabled YES \
    -default-test-execution-time-allowance 300 \
    -maximum-test-execution-time-allowance 300 \
    -only-testing:KriaSimDriveUITests/DriveUITests/testDrive \
    CODE_SIGNING_ALLOWED=NO \
    "KRIA_RUN_DIR=${dir}" \
    test-without-building >"$dir/logs/drive-${journey}.log" 2>&1 || status=$?
  ios_stop_record "$dir"
  ios_stop_shots "$dir"
  if [[ ! -f "$evidence/result.txt" ]]; then
    {
      printf 'verdict=failed\n'
      printf 'journey=%s\n' "$journey"
      printf 'xcodebuild=%s\n' "$status"
      printf 'log=%s\n' "$dir/logs/drive-${journey}.log"
    } > "$evidence/result.txt"
  fi
  if [[ "$status" != "0" ]]; then
    die "ios-drive ${journey} failed (xcodebuild ${status}). See $dir/logs/drive-${journey}.log and ${evidence}/result.txt"
  fi
  local verdict
  verdict="$(grep -E '^verdict=' "$evidence/result.txt" | tail -n 1 | cut -d= -f2-)"
  log "verdict=${verdict} journey=${journey} evidence=${evidence} video=${video}"
  [[ -f "$video" ]] || die "recordVideo did not leave ${video}"
}

cmd_ios_cleanup() {
  local dir
  dir="$(run_dir "${1:-}")"
  [[ "$(meta_get "$dir" SURFACE)" == "ios" ]] || die "run is not an iOS run: $(basename "$dir")"
  local id evidence
  id="$(meta_get "$dir" RUN_ID)"
  evidence="$(meta_get "$dir" EVIDENCE)"
  ios_stop "$dir"
  if [[ -f "$CURRENT" && "$(cat "$CURRENT")" == "$id" ]]; then
    rm -f "$CURRENT"
  fi
  log "stopped ${id}. Evidence remains at ${evidence}"
}

cmd_ios_runs() {
  shopt -s nullglob
  local dir surface
  for dir in "$ROOT/runs"/*; do
    [[ -f "$dir/meta.env" ]] || continue
    surface="$(meta_get "$dir" SURFACE)"
    if [[ "$surface" == "ios" ]]; then
      printf '%s surface=ios status=%s simulator=%s\n' \
        "$(meta_get "$dir" RUN_ID)" \
        "$(meta_get "$dir" STATUS)" \
        "$(meta_get "$dir" SIM_UDID)"
    fi
  done
}
