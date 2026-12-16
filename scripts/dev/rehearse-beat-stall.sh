#!/usr/bin/env bash
# rehearse-beat-stall.sh — local rehearsal of a Beat stall on a running `light` worker
# and its manual recovery (KRI-1650 incident, KRI-1801 proof). Never contacts Fly.
#
# 1. Starts the API, a render worker (`celery` queue) and a `light` worker with the
#    fly.toml command (`-Q maintenance,agent-control -B`), on a private `_test`
#    database, an empty Redis database and local file storage.
# 2. Clean run: a phone export that was uploaded but never confirmed (screen locked)
#    is finished by the server sweep (tasks.finalize_uploaded_device_exports).
# 3. Stall: SIGSTOPs the embedded Beat child while the worker parent stays up (Fly
#    would still report the machine `started`), seeds a second such export and polls
#    until /health/beat reports stale. The export must keep waiting.
# 4. Recovery: kills and restarts the whole `light` worker (= `fly machine restart`),
#    then checks /health/beat recovers and the waiting export publishes exactly once.
#
# Output: .dev/beat-stall-rehearsal/{timeline.txt,report.json,*.log}. Exit 0 only when
# every check passed. Takes about BEAT_HEARTBEAT_STALE_AFTER_MIN (default 10, the
# production value) plus ~6 minutes. Runbook: docs/runbooks/stalled-scheduler-recovery.md
set -uo pipefail

REPO="$(git rev-parse --show-toplevel)"
API="$REPO/src/apps/api"
PY="$API/.venv/bin/python"
HELPER="$REPO/scripts/dev/beat_stall_rehearsal.py"
OUT="$REPO/.dev/beat-stall-rehearsal"
DB_NAME="${REHEARSAL_DB:-nova_beat_stall_rehearsal_test}"
REDIS_DB="${REHEARSAL_REDIS_DB:-9}"
PORT="${REHEARSAL_PORT:-8017}"
STALE_MIN="${BEAT_HEARTBEAT_STALE_AFTER_MIN:-10}"
PGUSER_NAME="${PGUSER:-$(id -un)}"

die() { echo "rehearse-beat-stall: $*" >&2; exit 2; }
[[ "$DB_NAME" == *_test ]] || die "REHEARSAL_DB must end in _test"
[ -x "$PY" ] || die "API venv missing: $PY (run scripts/worktree-setup.sh)"
pg_isready -h localhost >/dev/null 2>&1 || die "local Postgres is not running"
[ "$(redis-cli -n "$REDIS_DB" dbsize 2>/dev/null)" = "0" ] \
  || die "Redis database $REDIS_DB is not empty or not reachable; pick another with REHEARSAL_REDIS_DB"
! lsof -ti ":$PORT" >/dev/null 2>&1 || die "port $PORT is in use; pick another with REHEARSAL_PORT"

rm -rf "$OUT" && mkdir -p "$OUT/bucket"
dropdb -h localhost --if-exists "$DB_NAME" && createdb -h localhost "$DB_NAME" || die "createdb $DB_NAME failed"

export DATABASE_URL="postgresql://${PGUSER_NAME}@localhost:5432/${DB_NAME}"
export REDIS_URL="redis://localhost:6379/${REDIS_DB}"
export NOVA_CELERY_QUEUE_NAMESPACE=beatstall
export STORAGE_PROVIDER=local E2E_FIXTURES=true STORAGE_BUCKET=nova-rehearsal
export LOCAL_STORAGE_ROOT="$OUT/bucket" LOCAL_STORAGE_BASE_URL=http://storage.test
export OPENAI_API_KEY=sk-test TOKEN_ENCRYPTION_KEY=test-key-not-used-in-unit-tests
export ALLOWED_ORIGINS='["http://localhost:3000"]'
export BEAT_HEARTBEAT_STALE_AFTER_MIN="$STALE_MIN"
# The seeded recipe is a phone render: same settings tests/kria/test_render_retry_postgres.py uses.
export KRIA_RUNTIME_V2_ENABLED=true KRIA_BRIEF_BINDING_ENABLED=false IOS_DEVICE_ONLY_MODE=false
export IOS_NATIVE_DEVICE_ONLY_ENABLED=true PHONE_RENDERING_ENABLED=true
export PHONE_RENDER_VERIFIED_FEATURES='["basicComposition","local1080Export"]'
# macOS only: forked Celery children crash in CoreFoundation (ObjC init, and libpq's
# Kerberos probe) without these. Production runs Linux and needs neither.
export OBJC_DISABLE_INITIALIZE_FORK_SAFETY=YES PGGSSENCMODE=disable no_proxy='*'
export PYTHONPATH="$API"

(cd "$API" && "$PY" -m alembic upgrade head >"$OUT/migrate.log" 2>&1) || die "migration failed ($OUT/migrate.log)"

# One pid file per process (macOS bash 3.2 has no associative arrays).
pid_of() { cat "$OUT/$1.pid" 2>/dev/null; }
start() {
  local name="$1"; shift
  (cd "$API" && exec nohup "$@" >>"$OUT/$name.log" 2>&1) &
  echo $! >"$OUT/$name.pid"
}
stop() {
  local pid
  pid="$(pid_of "$1")"
  [ -n "$pid" ] || return 0
  pkill -KILL -P "$pid" 2>/dev/null
  kill -KILL "$pid" 2>/dev/null
  wait "$pid" 2>/dev/null
  rm -f "$OUT/$1.pid"
}
start_light() {
  # fly.toml: light = "celery -A app.worker worker --loglevel=info --concurrency=2 -Q maintenance,agent-control -B"
  start light .venv/bin/celery -A app.worker worker --loglevel=info --concurrency=2 \
    -Q maintenance,agent-control -B -s "$OUT/celerybeat-schedule" -n light-rehearsal@%h
}
PASSED=false
cleanup() {
  for name in api worker light; do stop "$name"; done
  redis-cli -n "$REDIS_DB" flushdb >/dev/null 2>&1
  if [ "$PASSED" = true ]; then
    dropdb -h localhost --if-exists "$DB_NAME" >/dev/null 2>&1
  else
    echo "rehearse-beat-stall: kept database $DB_NAME for inspection (dropdb -h localhost $DB_NAME)" >&2
  fi
}
trap cleanup EXIT

now() { date -u +%FT%TZ; }
event() { echo "$(now) $*" | tee -a "$OUT/timeline.txt"; }
health() { curl -s -m 5 -w ' HTTP %{http_code}' "localhost:$PORT/health/beat"; }
state() { (cd "$API" && "$PY" "$HELPER" state "$1" "$OUT/cases.json" 2>>"$OUT/helper.log" | tail -1); }
seed() {
  local out
  out=$(cd "$API" && "$PY" "$HELPER" seed "$1" "$OUT/cases.json" 2>>"$OUT/helper.log" | tail -1)
  [[ "$out" == "{"* ]] || die "seeding '$1' failed: see $OUT/helper.log"
  echo "$out"
}
field() { python3 -c 'import json,sys; print(json.loads(sys.argv[1])[sys.argv[2]])' "$1" "$2" 2>/dev/null; }
# wait_until <timeout-s> <interval-s> <command...>: true once the command succeeds.
wait_until() {
  local deadline=$((SECONDS + $1)) interval="$2"; shift 2
  until "$@"; do [ "$SECONDS" -ge "$deadline" ] && return 1; sleep "$interval"; done
}
healthy() { [[ "$(health)" == *"HTTP 200" ]]; }
published() { [ "$(field "$(state "$1")" phase)" = "published" ]; }

CHECKS=()
check() {  # check <name> <true|false> <detail>
  CHECKS+=("$(python3 -c 'import json,sys; print(json.dumps({"check": sys.argv[1], "passed": sys.argv[2] == "true", "detail": sys.argv[3]}))' "$1" "$2" "$3")")
  event "CHECK $1: $([ "$2" = true ] && echo PASS || echo FAIL) — $3"
}

# ── 0. Start ────────────────────────────────────────────────────────────────────
start api .venv/bin/uvicorn app.main:app --port "$PORT"
start worker .venv/bin/celery -A app.worker worker --loglevel=info --concurrency=1 -Q celery -n worker-rehearsal@%h
start_light
event "START api, worker and light (Beat embedded, fly.toml command), stale after ${STALE_MIN} min"
wait_until 180 3 healthy && ok=true || ok=false
check beat_healthy_at_start "$ok" "$(health)"

# ── 1. Clean run ────────────────────────────────────────────────────────────────
seeded=$(seed clean) || exit 2
event "SEED clean $seeded"
t0=$SECONDS
wait_until 300 5 published clean && ok=true || ok=false
check clean_export_published_by_server "$ok" "after $((SECONDS - t0)) s: $(state clean)"

# ── 2. Stall Beat inside a running light worker ────────────────────────────────
BEAT=$(lsof -t "$OUT"/celerybeat-schedule* 2>/dev/null | sort -u | head -1)
[ -n "$BEAT" ] || die "could not find the Beat child (no process holds the schedule file)"
kill -STOP "$BEAT"
event "STALL SIGSTOP Beat child $BEAT; light worker parent $(pid_of light) keeps running"
seeded=$(seed stalled) || exit 2
event "SEED stalled $seeded"
stale_polls=0 waited_while_stale=true parent_up=true
deadline=$((SECONDS + STALE_MIN * 60 + 300))
while [ "$SECONDS" -lt "$deadline" ]; do
  h=$(health); s=$(state stalled)
  p=$(ps -o stat= -p "$(pid_of light)" | tr -d ' '); b=$(ps -o stat= -p "$BEAT" | tr -d ' ')
  event "POLL light=${p:-gone} beat=${b:-gone} health=$h export=$(field "$s" phase)"
  [ -n "$p" ] || parent_up=false
  [ "$(field "$s" phase)" = "syncing" ] || waited_while_stale=false
  [[ "$h" == *"HTTP 503" ]] && stale_polls=$((stale_polls + 1))
  [ "$stale_polls" -ge 2 ] && break
  sleep 30
done
check health_beat_reports_stale "$([ "$stale_polls" -ge 2 ] && echo true || echo false)" "$(health)"
check light_worker_still_running_during_stall "$parent_up" "worker parent $(pid_of light) stayed up while Beat was frozen"
check export_waits_while_beat_is_stalled "$waited_while_stale" "$(state stalled)"

# ── 3. Recover: restart the whole light worker (fly machine restart) ───────────
stop light
start_light
event "RESTART light worker (new parent $(pid_of light))"
t0=$SECONDS
wait_until 180 3 healthy && ok=true || ok=false
check beat_healthy_after_restart "$ok" "after $((SECONDS - t0)) s: $(health)"
t0=$SECONDS
wait_until 360 5 published stalled && ok=true || ok=false
check waiting_export_published_after_restart "$ok" "after $((SECONDS - t0)) s from restart: $(state stalled)"

# One more finalizer tick (2 min): nothing is published or announced twice.
sleep 130
for label in clean stalled; do
  s=$(state "$label")
  once=$([ "$(field "$s" published_attempt_is_the_upload)" = True ] \
    && [ "$(field "$s" video_ready_activities)" = 1 ] \
    && [ "$(field "$s" attached_uploads)" = 1 ] \
    && [ "$(field "$s" server_finalize_runs)" = 1 ] && echo true || echo false)
  check "${label}_published_exactly_once" "$once" "$s"
done

# ── Report ──────────────────────────────────────────────────────────────────────
printf '%s\n' "${CHECKS[@]}" | python3 -c '
import json, subprocess, sys
checks = [json.loads(line) for line in sys.stdin if line.strip()]
head = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
print(json.dumps({"tested_head": head, "passed": all(c["passed"] for c in checks), "checks": checks}, indent=2))
' >"$OUT/report.json"
python3 -c 'import json,sys; sys.exit(0 if json.load(open(sys.argv[1]))["passed"] else 1)' "$OUT/report.json"
status=$?
[ "$status" = 0 ] && PASSED=true
event "DONE $([ "$status" = 0 ] && echo 'all checks passed' || echo 'a check FAILED') — $OUT/report.json"
exit "$status"
