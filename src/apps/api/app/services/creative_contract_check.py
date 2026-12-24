"""Generation-bound mode for creative phone-contract checks.

The stamp is written once, beside the length policy, when a job is approved.
Workers read that stamp. A job approved before the stamp existed falls back to
``settings.creator_creative_contract_check_mode``; an unreadable value fails
closed to ``enforce`` so a bad stamp cannot silently ship a broken edit.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.services.contract_check_rollout import ENFORCE, LOG_ONLY, RolloutMode

CREATIVE_CHECK_MODE_FIELD = "creative_contract_check_mode"
_MODES = {LOG_ONLY, ENFORCE}


def _mode(value: object) -> RolloutMode | None:
    if value in _MODES:
        return value
    return None


def stamp_creative_check_mode(assembly: Mapping[str, Any], mode: str) -> dict[str, Any]:
    """Copy ``assembly`` with the creative-check mode frozen on it."""
    parsed = _mode(mode)
    if parsed is None:
        raise ValueError("creative contract check mode must be log_only or enforce")
    return {**assembly, CREATIVE_CHECK_MODE_FIELD: parsed}


def read_creative_check_mode(assembly: Mapping[str, Any] | None) -> RolloutMode:
    """The mode stamped on this job, else the current setting for an unstamped job."""
    raw = assembly.get(CREATIVE_CHECK_MODE_FIELD) if isinstance(assembly, Mapping) else None
    stamped = _mode(raw)
    if stamped is not None:
        return stamped
    if raw is not None:
        # A present but unreadable stamp is not a license to soften the check.
        return ENFORCE
    from app.config import settings  # noqa: PLC0415

    return _mode(settings.creator_creative_contract_check_mode) or ENFORCE
