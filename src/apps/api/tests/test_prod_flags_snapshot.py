"""Guard: the production flag snapshot describes the current `Settings` (KRI-1375).

A new boolean flag or allowlist must be seen by `scripts/prod_flag_snapshot.py refresh`
before a test claims to run "as production does"; otherwise it silently runs at its code
default. The failure message names the refresh command.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

SCRIPT = Path(__file__).parents[1] / "scripts" / "prod_flag_snapshot.py"
SPEC = importlib.util.spec_from_file_location("prod_flag_snapshot", SCRIPT)
assert SPEC and SPEC.loader
prod_flag_snapshot = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = prod_flag_snapshot
SPEC.loader.exec_module(prod_flag_snapshot)


def test_snapshot_describes_current_settings() -> None:
    found = prod_flag_snapshot.problems(prod_flag_snapshot.load())
    assert not found, (
        "tests/prod_flags.snapshot.json is out of date; run "
        "`python scripts/prod_flag_snapshot.py refresh [--live]` and commit it:\n"
        + "\n".join(found)
    )


def _claims(line: str) -> bool:
    found = prod_flag_snapshot.ON_IN_PROD.search(line)
    return bool(found) and not prod_flag_snapshot._is_not_a_current_claim(line, found)


def test_a_current_on_in_prod_line_is_a_claim() -> None:
    assert _claims("`X_ENABLED` and `Y_ENABLED`, both on in prod since 2026-11-04")
    assert _claims("- `CLIP_FACTS_ENABLED` — **ON in prod** (code default `false`)")


def test_negated_conditional_or_past_mentions_are_not_claims() -> None:
    for line in (
        "`X_ENABLED` is not on in prod yet",
        "`X_ENABLED` was live in prod until the rollback",
        "`X_ENABLED` is never ON in prod without the twin flag",
        "turn `X_ENABLED` on only if it is ON in prod for the cohort",
    ):
        assert not _claims(line), line


# `refresh --fly-digests` (KRI-1879). The failure modes these rule out are listed in
# docs/reviews/prod-snapshot-fly-digests-2026-12.md; the numbers below refer to that list.
ON, OFF = "digest-shared-with-a-true-secret", "digest-shared-with-a-false-secret"


def _secret(name: str, digest: str, status: str = "Deployed") -> dict[str, str]:
    return {"name": name, "digest": digest, "status": status}


def _anchored_snapshot() -> dict:
    snapshot = prod_flag_snapshot.build(None)
    snapshot["settings"]["phone_rendering_enabled"] = {
        "value": True,
        "source": prod_flag_snapshot.LIVE_SOURCE,
    }
    snapshot["settings"]["cloud_render_execution_enabled"] = {
        "value": False,
        "source": "decisions-md:2026-11-02",
    }
    return snapshot


ANCHOR_SECRETS = [
    _secret("PHONE_RENDERING_ENABLED", ON),
    _secret("CLOUD_RENDER_EXECUTION_ENABLED", OFF),
]
# What GET /admin/kria/phone-render-config answers in the same run (13).
LIVE = {
    "phone_rendering_enabled": True,
    "cloud_render_execution_enabled": False,
    "verified_features": [],
}


def test_fly_digests_change_only_entries_that_disagree_with_production() -> None:
    snapshot = _anchored_snapshot()
    settings = snapshot["settings"]
    settings["edit_proposal_semantic_enabled"] = {"value": False, "source": "job-data:route"}
    settings["media_tilt_enabled"] = {"value": True, "source": "legacy-fly-digest-2026-10-08"}
    settings["speaker_background_enabled"] = {
        "value": True,
        "source": "legacy-fly-digest-2026-10-08",
    }
    settings["clip_dim_enabled"] = {"value": True, "source": "legacy-fly-digest-2026-10-08"}
    secrets = ANCHOR_SECRETS + [
        _secret("KRIA_APPROVAL_READINESS_ENABLED", ON),  # default false, on in prod
        _secret("RENDER_AUTOSTOP_ENABLED", ON),  # (8) declared in capitals
        _secret("EDIT_PROPOSAL_SEMANTIC_ENABLED", ON),  # (7) job data outranks
        _secret("COLOR_MOMENTS_ENABLED", "a-third-digest"),  # (5) neither reference
        _secret("MEDIA_CLIP_FACTS_STAGED_ENABLED", ON),  # not a setting at all
        _secret("TALKING_MUSIC_ENABLED", ON, status="Staged"),  # (6) not deployed
        _secret("MEDIA_TILT_ENABLED", OFF),  # turned off since the old record
        # (9) SPEAKER_BACKGROUND_ENABLED has no secret any more: code default
        _secret("CLIP_DIM_ENABLED", ON),  # (11) agrees: untouched
        _secret("KRIA_APPROVAL_READINESS_USER_IDS", ON),  # (10) a list, not compared
        _secret("MAIN_CREATOR_MODEL", OFF),  # (10) a model name, not compared
    ]

    changes, notes = prod_flag_snapshot.fly_digest_evidence(snapshot, secrets, LIVE)

    assert changes == {
        "kria_approval_readiness_enabled": True,
        "RENDER_AUTOSTOP_ENABLED": True,
        "media_tilt_enabled": False,
        "speaker_background_enabled": False,
    }
    reported = "\n".join(notes)
    for name in (
        "edit_proposal_semantic_enabled",
        "color_moments_enabled",
        "talking_music_enabled",
    ):
        assert name in reported
    for digest in (ON, OFF, "a-third-digest"):  # (1)
        assert digest not in reported


def test_fly_digests_stop_unless_this_run_read_both_references() -> None:
    for live, secrets in (
        ({**LIVE, "phone_rendering_enabled": False}, ANCHOR_SECRETS),  # (2)(13) turned off since
        ({**LIVE, "cloud_render_execution_enabled": True}, ANCHOR_SECRETS),  # (3)(13) turned on
        (  # (14) an API from before the field: the recorded `false` must not stand in
            {k: v for k, v in LIVE.items() if k != "cloud_render_execution_enabled"},
            ANCHOR_SECRETS,
        ),
        ({k: v for k, v in LIVE.items() if k != "phone_rendering_enabled"}, ANCHOR_SECRETS),
        ({**LIVE, "cloud_render_execution_enabled": "false"}, ANCHOR_SECRETS),  # not a boolean
        (LIVE, [_secret("PHONE_RENDERING_ENABLED", ON)]),  # no false secret to compare with
        (  # (4) one digest for both
            LIVE,
            [_secret("PHONE_RENDERING_ENABLED", ON), _secret("CLOUD_RENDER_EXECUTION_ENABLED", ON)],
        ),
        (  # (6) a reference that is staged, not deployed
            LIVE,
            [
                _secret("PHONE_RENDERING_ENABLED", ON),
                _secret("CLOUD_RENDER_EXECUTION_ENABLED", OFF, status="Staged"),
            ],
        ),
    ):
        try:
            prod_flag_snapshot.fly_digest_evidence(_anchored_snapshot(), secrets, live)
        except SystemExit:
            continue
        raise AssertionError(f"compared digests without both references read this run: {live}")


class _Refresh:
    """`main(["refresh", ...])` with production reads and the file write replaced."""

    def __init__(self, monkeypatch, live) -> None:
        self.written: list[dict] = []
        self.live_reads = 0

        def read_live() -> dict:
            self.live_reads += 1
            if isinstance(live, BaseException):
                raise live
            return dict(live)

        monkeypatch.setattr(prod_flag_snapshot, "read_live_phone_config", read_live)
        monkeypatch.setattr(prod_flag_snapshot, "read_fly_secret_digests", lambda: ANCHOR_SECRETS)
        monkeypatch.setattr(prod_flag_snapshot, "write", lambda snap, *a: self.written.append(snap))


def _recorded_features() -> list[str]:
    return prod_flag_snapshot.load()["settings"]["phone_render_verified_features"]["value"]


def test_refresh_fly_digests_reads_production_in_the_same_run(monkeypatch) -> None:  # (13)
    live = {**LIVE, "verified_features": _recorded_features()}
    refresh = _Refresh(monkeypatch, live)

    assert prod_flag_snapshot.main(["refresh", "--fly-digests"]) == 0

    assert refresh.live_reads == 1
    (written,) = refresh.written
    live_source = prod_flag_snapshot.LIVE_SOURCE
    for name, value in (
        ("phone_rendering_enabled", True),
        ("cloud_render_execution_enabled", False),
    ):
        assert written["settings"][name] == {"value": value, "source": live_source}


def test_refresh_fly_digests_writes_nothing_without_both_references(monkeypatch) -> None:
    old_api = {k: v for k, v in LIVE.items() if k != "cloud_render_execution_enabled"}
    for live in (old_api, SystemExit("prod phone-render-config read failed")):  # (14)(15)
        refresh = _Refresh(monkeypatch, live)
        try:
            prod_flag_snapshot.main(["refresh", "--fly-digests"])
        except SystemExit:
            assert refresh.written == []
            continue
        raise AssertionError(f"refresh --fly-digests wrote the snapshot after live read {live}")


def test_refresh_live_alone_keeps_working_on_an_older_production_api(monkeypatch) -> None:  # (16)
    recorded = prod_flag_snapshot.load()["settings"]["cloud_render_execution_enabled"]
    old_api = {
        "phone_rendering_enabled": True,
        "verified_features": _recorded_features(),
    }
    refresh = _Refresh(monkeypatch, old_api)

    assert prod_flag_snapshot.main(["refresh", "--live"]) == 0

    (written,) = refresh.written
    assert written["settings"]["cloud_render_execution_enabled"] == recorded


def test_fly_secret_list_keeps_names_statuses_and_digests_only() -> None:
    class Completed:
        def __init__(self, returncode: int, stdout: str) -> None:
            self.returncode, self.stdout, self.stderr = returncode, stdout, "not logged in"

    listed = '[{"name": "X_ENABLED", "digest": "d", "status": "Deployed", "value": "leak"}]'
    secrets = prod_flag_snapshot.read_fly_secret_digests(run=lambda *a, **k: Completed(0, listed))
    assert secrets == [{"name": "X_ENABLED", "digest": "d", "status": "Deployed"}]  # (1)
    for broken in (Completed(1, ""), Completed(0, "Error: no access token")):  # (12)
        try:
            prod_flag_snapshot.read_fly_secret_digests(run=lambda *a, b=broken, **k: b)
        except SystemExit as exc:
            assert "leak" not in str(exc)
            continue
        raise AssertionError("an unreadable `fly secrets list` was accepted")


def test_set_accepts_a_setting_declared_in_capitals() -> None:  # (8)
    snapshot = prod_flag_snapshot.build(None)
    name, value = prod_flag_snapshot._parse_assignment("RENDER_AUTOSTOP_ENABLED=true")
    prod_flag_snapshot.apply_evidence(snapshot, {name: value}, source="s", description="d")
    assert snapshot["settings"]["RENDER_AUTOSTOP_ENABLED"] == {"value": True, "source": "s"}
