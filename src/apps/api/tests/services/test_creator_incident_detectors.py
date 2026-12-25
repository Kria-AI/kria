"""KRI-1809: each record shape maps to the right incident kind, or to none.

Failure modes written down before the detectors:
 FM1 a failed turn, a refused turn, a turn out of claims, a failed render, a phone render the
     reaper gave up on and a render with no heartbeat each become exactly one incident of the
     right kind (terminal_failure / refusal / stalled), stage and stable code;
 FM5 a draft waiting for approval, one that expired undecided, a cancelled turn or render, the
     phone's Stop (a pause) and work still running become no incident: each is set aside under
     its own label, so the reader sees it was looked at;
 FM6 a successful turn, a finished render and a quiet account become nothing at all: no row is
     ever made from an absence (a phone that went quiet is `missing_evidence`, not a failure);
 FM7 one refusal is recorded, but only a repeat (same creator twice in 7 days, or two creators)
     lists its group as unresolved; a single one shows under "seen once".
 FM19 a one-off failure (a render or turn failure that did not come back under that rule) is
     hidden, or listed in among the repeats so a reader cannot tell the two apart (Tadic,
     2026-12-21: keep one-offs visible but distinct from repeated groups).
 Also: a retried failure keeps the same occurrence key as its current copy (no double count),
 codes are scrubbed to code shape, and a failed turn paired with its failed render is one attempt.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from app.services import creator_incidents as ci

NOW = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)


def _turn(**over):
    row = {
        "id": uuid.uuid4(),
        "status": "completed",
        "created_at": NOW - timedelta(hours=2),
        "completed_at": NOW - timedelta(hours=1),
        "updated_at": NOW - timedelta(hours=1),
        "error_code": None,
        "error_reason": None,
        "error_outcome": None,
        "outcome_kind": None,
        "outcome_code": None,
        "cleared": None,
    }
    row.update(over)
    return row


def _job(**over):
    row = {
        "id": uuid.uuid4(),
        "status": "variants_ready",
        "failure_reason": None,
        "created_at": NOW - timedelta(hours=3),
        "started_at": NOW - timedelta(hours=3),
        "finished_at": NOW - timedelta(hours=2),
        "updated_at": NOW - timedelta(hours=2),
        "worker_heartbeat_at": None,
        "cleared": None,
        "on_phone": False,
        "paused": False,
    }
    row.update(over)
    return row


def _only(detection):
    assert detection.set_aside is None
    assert len(detection.occurrences) == 1, detection.occurrences
    return detection.occurrences[0]


# ── FM1: each kind ──────────────────────────────────────────────────────────


def test_failed_turn_is_a_terminal_failure_at_its_failure_time():
    failed_at = NOW - timedelta(minutes=7)
    occ = _only(
        ci.detect_turn(
            _turn(status="failed", completed_at=failed_at, error_code="runtime_turn_failed")
        )
    )
    assert (occ.kind, occ.stage, occ.code) == ("terminal_failure", "chat", "runtime_turn_failed")
    assert occ.occurred_at == failed_at
    assert occ.occurrence_key == f"failed@{failed_at.isoformat()}"


def test_render_refused_before_a_job_exists_keeps_its_reason_at_the_dispatch_stage():
    # KRI-1692: the turn fails with render_dispatch_failed; the reason is the real cause.
    occ = _only(
        ci.detect_turn(
            _turn(
                status="failed",
                error_code="render_dispatch_failed",
                error_outcome="speech_cleanup_unavailable_on_phone",
            )
        )
    )
    assert (occ.kind, occ.stage, occ.code) == (
        "terminal_failure",
        "dispatch",
        "speech_cleanup_unavailable_on_phone",
    )
    occ = _only(
        ci.detect_turn(
            _turn(status="failed", error_code="render_dispatch_failed", error_reason="gate_x")
        )
    )
    assert occ.code == "gate_x"


def test_refused_blocked_and_recovery_replies_are_refusals():
    for kind in ("refused", "blocked", "recovery"):
        occ = _only(
            ci.detect_turn(_turn(outcome_kind=kind, outcome_code="editor_target_no_render"))
        )
        assert (occ.kind, occ.stage, occ.code) == ("refusal", "chat", "editor_target_no_render")
        assert occ.occurrence_key == "refusal"


def test_turn_out_of_claims_is_a_stall():
    occ = _only(ci.detect_turn(_turn(status="failed", error_code="runtime_turn_claims_exhausted")))
    assert (occ.kind, occ.stage, occ.code) == ("stalled", "chat", "runtime_turn_claims_exhausted")


def test_failed_render_is_a_terminal_failure_numbered_after_its_retried_ones():
    occ = _only(ci.detect_job(_job(status="processing_failed", failure_reason="ffmpeg_error"), NOW))
    assert (occ.kind, occ.stage, occ.code) == ("terminal_failure", "render", "ffmpeg_error")
    assert occ.occurrence_key == "failure#1"
    retried = [{"reason": "plan_ai_timeout", "at": (NOW - timedelta(hours=5)).isoformat()}]
    detection = ci.detect_job(
        _job(status="processing_failed", failure_reason="ffmpeg_error", cleared=retried), NOW
    )
    assert [o.occurrence_key for o in detection.occurrences] == ["failure#1", "failure#2"]
    assert [o.code for o in detection.occurrences] == ["plan_ai_timeout", "ffmpeg_error"]


def test_failed_render_without_a_reason_gets_the_reports_code():
    occ = _only(ci.detect_job(_job(status="variants_failed"), NOW))
    assert occ.code == "no_reason_variants_failed"


def test_phone_render_failure_and_the_reapers_stale_code():
    occ = _only(
        ci.detect_job(
            _job(status="awaiting_device", failure_reason="renderer_crashed", on_phone=True), NOW
        )
    )
    assert (occ.kind, occ.stage, occ.code) == (
        "terminal_failure",
        "phone_render",
        "renderer_crashed",
    )
    occ = _only(
        ci.detect_job(
            _job(status="awaiting_device", failure_reason="device_render_stale", on_phone=True), NOW
        )
    )
    assert (occ.kind, occ.stage, occ.code) == ("stalled", "phone_render", "device_render_stale")


def test_render_with_no_heartbeat_for_thirty_minutes_is_a_stall_in_its_failure_slot():
    beat = NOW - timedelta(minutes=31)
    occ = _only(ci.detect_job(_job(status="rendering", worker_heartbeat_at=beat), NOW))
    assert (occ.kind, occ.stage, occ.code) == ("stalled", "render", "no_heartbeat")
    # The same slot the reaper's failure will take, so the stall and its failure are one.
    assert occ.occurrence_key == "failure#1"
    assert occ.occurred_at == beat
    reaped = _only(ci.detect_job(_job(status="processing_failed", failure_reason="unknown"), NOW))
    assert reaped.occurrence_key == occ.occurrence_key


# ── retries never count twice ───────────────────────────────────────────────


def test_a_retried_turn_failure_keeps_the_key_of_its_current_copy():
    failed_at = NOW - timedelta(days=2, microseconds=123)
    current = _only(
        ci.detect_turn(
            _turn(status="failed", completed_at=failed_at, error_code="runtime_turn_failed")
        )
    )
    # record_cleared_turn_failure stamps the failure time, then the retry resets the turn.
    logged = [{"reason": "runtime_turn_failed", "at": failed_at.isoformat()}]
    after = ci.detect_turn(
        _turn(status="awaiting_approval", completed_at=failed_at, cleared=logged)
    )
    assert [o.occurrence_key for o in after.occurrences] == [current.occurrence_key]
    assert after.set_aside == "waiting_for_approval"


def test_a_retried_render_failure_keeps_the_key_of_its_current_copy():
    current = _only(ci.detect_job(_job(status="processing_failed", failure_reason="x_failed"), NOW))
    # record_cleared_failure stamps the RETRY time, so the key is the failure's place in line.
    logged = [{"reason": "x_failed", "at": NOW.isoformat()}]
    after = ci.detect_job(_job(status="rendering", worker_heartbeat_at=NOW, cleared=logged), NOW)
    assert [o.occurrence_key for o in after.occurrences] == [current.occurrence_key]
    assert after.set_aside == "active"


def test_codes_are_scrubbed_and_log_entries_without_a_time_are_not_invented():
    occ = _only(ci.detect_turn(_turn(status="failed", error_code="SECRET words with spaces")))
    assert occ.code == "other"
    detection = ci.detect_job(
        _job(cleared=[{"reason": "x", "at": "not a time"}, "junk", {"reason": "y"}]), NOW
    )
    assert detection.occurrences == []
    assert detection.set_aside == "missing_evidence"


# ── FM5: set aside, never an incident ───────────────────────────────────────


def test_waiting_cancelled_paused_and_active_states_are_set_aside():
    cases = {
        "waiting_for_approval": [
            ci.detect_turn(_turn(status="awaiting_approval")),
            ci.detect_turn(_turn(status="failed", error_code="approval_expired")),
            ci.detect_turn(_turn(status="failed", error_code="source_replaced")),
        ],
        "cancelled": [
            ci.detect_turn(_turn(status="cancelled")),
            ci.detect_job(_job(status="cancelled"), NOW),
            ci.detect_job(
                _job(
                    status="awaiting_device",
                    on_phone=True,
                    paused=True,
                    updated_at=NOW - timedelta(days=3),
                ),
                NOW,
            ),
        ],
        "active": [
            ci.detect_turn(_turn(status=s))
            for s in ("pending", "queued", "planning", "executing", "observing")
        ]
        + [
            ci.detect_job(
                _job(status="rendering", worker_heartbeat_at=NOW - timedelta(minutes=2)), NOW
            ),
            ci.detect_job(_job(status="queued"), NOW),
            ci.detect_job(_job(status="awaiting_device", on_phone=True, updated_at=NOW), NOW),
        ],
    }
    for label, detections in cases.items():
        for detection in detections:
            assert detection.occurrences == [], (label, detection)
            assert detection.set_aside == label, (label, detection)


def test_superseded_and_inert_turns_are_not_attempts():
    for detection in (
        ci.detect_turn(_turn(status="superseded")),
        ci.detect_turn(_turn(outcome_kind="superseded", outcome_code="newer_message")),
        ci.detect_turn(_turn(outcome_kind="inert", outcome_code="duplicate")),
    ):
        assert detection.occurrences == []
        assert detection.set_aside in (None, "cancelled")


# ── FM6: nothing from an absence or a success ───────────────────────────────


def test_success_and_silence_make_no_incident():
    assert ci.detect_turn(_turn()) == ci.Detection([], None)
    assert ci.detect_job(_job(), NOW) == ci.Detection([], None)
    assert ci.detect_job(_job(status="draft"), NOW) == ci.Detection([], None)
    # A phone that went quiet: the server cannot tell; not a failure.
    quiet = ci.detect_job(
        _job(status="awaiting_device", on_phone=True, updated_at=NOW - timedelta(hours=2)), NOW
    )
    assert quiet == ci.Detection([], "missing_evidence")


def test_job_success_time_drives_recovery():
    done = NOW - timedelta(minutes=5)
    assert ci.job_success_at(_job(status="variants_ready", finished_at=done)) == done
    assert ci.job_success_at(_job(status="posting_failed", finished_at=done)) == done
    assert ci.job_success_at(_job(status="processing_failed", failure_reason="x")) is None
    assert ci.job_success_at(_job(status="awaiting_device", on_phone=True)) is None


# ── FM7 and grouping ────────────────────────────────────────────────────────


def _incident(
    creator, *, kind="refusal", stage="chat", code="editor_target_no_render", at=NOW, **over
):
    row = {
        "id": uuid.uuid4(),
        "creator_id": creator,
        "kind": kind,
        "stage": stage,
        "code": code,
        "occurred_at": at,
        "recovered_at": None,
        "project_key": f"p-{creator}",
        "source_kind": "turn",
        "source_id": uuid.uuid4(),
        "linked_job_id": None,
        "evidence": "full",
    }
    row.update(over)
    return row


def test_a_single_refusal_is_seen_once_and_a_repeat_is_unresolved():
    a, b = uuid.uuid4(), uuid.uuid4()
    once = ci.group_incidents([_incident(a)])
    assert once["groups"] == []
    assert [g["code"] for g in once["seen_once"]] == ["editor_target_*"]

    same_creator_twice = ci.group_incidents(
        [_incident(a), _incident(a, at=NOW - timedelta(days=6))]
    )
    assert [g["attempts"] for g in same_creator_twice["groups"]] == [2]

    too_far_apart = ci.group_incidents([_incident(a), _incident(a, at=NOW - timedelta(days=8))])
    assert too_far_apart["groups"] == []

    two_creators = ci.group_incidents([_incident(a), _incident(b, at=NOW - timedelta(days=20))])
    assert [g["creators"] for g in two_creators["groups"]] == [2]


def test_a_single_failure_is_listed_and_a_recovered_one_is_counted_not_hidden():
    a = uuid.uuid4()
    rows = [
        _incident(
            a, kind="terminal_failure", stage="render", code="ffmpeg_error", source_kind="job"
        ),
        _incident(
            a,
            kind="terminal_failure",
            stage="render",
            code="ffmpeg_error",
            source_kind="job",
            recovered_at=NOW,
        ),
    ]
    result = ci.group_incidents(rows)
    [group] = result["groups"]
    assert (group["attempts"], group["recovered"], group["open"], group["creators"]) == (2, 1, 1, 1)
    # All recovered: not unresolved, still visible with status=all.
    rows[0]["recovered_at"] = NOW
    assert ci.group_incidents(rows)["groups"] == []
    assert [g["recovered"] for g in ci.group_incidents(rows, status="all")["groups"]] == [2]


def test_one_off_failures_stay_listed_but_apart_from_the_repeats():
    a, b = uuid.uuid4(), uuid.uuid4()

    def failure(creator, code, at=NOW):
        return _incident(
            creator, kind="terminal_failure", stage="render", code=code, source_kind="job", at=at
        )

    rows = [
        # One creator, nine days apart: not a repeat, though it has two attempts.
        failure(a, "a_spread_out"),
        failure(a, "a_spread_out", at=NOW - timedelta(days=9)),
        failure(a, "b_twice_this_week"),
        failure(a, "b_twice_this_week", at=NOW - timedelta(days=2)),
        failure(a, "c_once"),
        failure(a, "d_two_creators"),
        failure(b, "d_two_creators", at=NOW - timedelta(days=20)),
        _incident(a, code="e_single_refusal"),
    ]
    result = ci.group_incidents(rows)
    # Every repeat first, then each one-off: both visible, never mixed.
    assert [(g["code"], g["repeated"]) for g in result["groups"]] == [
        ("d_two_creators", True),
        ("b_twice_this_week", True),
        ("a_spread_out", False),
        ("c_once", False),
    ]
    assert [(g["code"], g["repeated"]) for g in result["seen_once"]] == [
        ("e_single_refusal", False)
    ]
    everything = ci.group_incidents(rows, status="all")["groups"]
    assert [g["repeated"] for g in everything] == [True, True, False, False, False]


def test_a_failed_turn_and_its_failed_render_are_one_attempt():
    a, job_id = uuid.uuid4(), uuid.uuid4()
    render = dict(kind="terminal_failure", stage="render", code="x_failed", source_kind="job")
    first = _incident(a, source_id=job_id, **render)
    second = _incident(a, source_id=job_id, **render)
    turn = dict(kind="terminal_failure", code="x_failed")
    linked = _incident(a, linked_job_id=job_id, **turn)
    by_reason = _incident(a, at=NOW - timedelta(minutes=1), **turn)
    other_project = _incident(a, project_key="elsewhere", **turn)
    left_over = _incident(a, **turn)
    # A link to a Job with no failure in the list pairs with nothing.
    dangling = _incident(a, project_key="p3", linked_job_id=uuid.uuid4(), **turn)
    result = ci.group_incidents(
        [first, second, linked, by_reason, other_project, left_over, dangling], status="all"
    )
    attempts = {(g["stage"], g["code"]): g["attempts"] for g in result["groups"]}
    # The linked turn takes one of its Job's failures; the earliest unlinked one takes the
    # other by project + code (weak); the one in another project, the one left over and the
    # dangling link stay their own attempts. One render failure never pairs twice.
    assert attempts == {("render", "x_failed"): 2, ("chat", "x_failed"): 3}
    assert result["weak_pairs"] == 1


def test_distinct_creators_count_once_across_projects():
    a, b = uuid.uuid4(), uuid.uuid4()
    rows = [
        _incident(a, kind="terminal_failure", code="c", project_key="p1"),
        _incident(a, kind="terminal_failure", code="c", project_key="p2"),
        _incident(b, kind="terminal_failure", code="c", project_key="p3"),
    ]
    [group] = ci.group_incidents(rows)["groups"]
    assert (group["creators"], group["attempts"]) == (2, 3)


def test_group_codes_collapse_editor_families_only():
    assert ci.group_code("editor_target_no_render") == "editor_target_*"
    assert ci.group_code("editor_make_it_pop") == "editor_*"
    assert ci.group_code("speech_cleanup_unavailable_on_phone") == (
        "speech_cleanup_unavailable_on_phone"
    )
