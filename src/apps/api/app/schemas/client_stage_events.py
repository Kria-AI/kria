"""What the phone saw at one stage of a send or a save, as codes only (KRI-1810).

The privacy promise lives in this schema: every field is an id, a number, a timestamp or a
word from a closed list. There is no free-text field, and an unknown field refuses the batch,
so prompt text, file names, media and URLs have nowhere to go.
`tests/schemas/test_client_stage_event_schema.py` reads the published JSON schema and fails on
any field that could hold free text. The vocabulary and the four cases it separates are in
`docs/runbooks/client-stage-events.md`.
"""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

# KRI-1841 (PR #2805) names why the composer's Send is off: `thinking`, `sending` and `acting`
# read here as `ignored_busy`; a stored outgoing message (`receiptPhase`) as
# `ignored_receipt_pending`; footage still on the way as `held_for_footage`. One vocabulary.
STAGE_CODES: dict[str, frozenset[str]] = {
    "submit": frozenset(
        {
            "tapped",
            "ignored_busy",
            "ignored_receipt_pending",
            "held_for_footage",
            "blocked_footage_failed",
            "not_sent_local",
            "refused_conflict",
            "refused_4xx",
            "refused_session",
            "refused_update_required",
            "unconfirmed_transport",
            "accepted",
        }
    ),
    "progress": frozenset(
        {
            "displayed",
            "accepted_refresh_failed",
            "refresh_failed_connection",
            "refresh_failed_server",
            "refresh_failed_other",
            # Reserved for the transcript-blank detector, which ships second (plan D11).
            "transcript_blank",
        }
    ),
    "recovery": frozenset(
        {
            "retry_tapped",
            "retry_resolved",
            "reconnect_tapped",
            "reconnect_ok",
            "reconnect_failed",
            "relaunch_restored_unconfirmed",
            "relaunch_returned_to_draft",
            "user_edited_blocked",
        }
    ),
    "save": frozenset(
        {
            "tapped",
            "saved",
            "permission_denied",
            "photos_error",
            "export_failed",
            "download_failed",
            "expired_background",
            "user_cancelled",
            "stale_version",
        }
    ),
}

Stage = Literal[*STAGE_CODES]
Code = Literal[*sorted(set().union(*STAGE_CODES.values()))]

MAX_BATCH_EVENTS = 20
# The plan said 8 KB, but 20 events with every optional field set are 9 KB compact and 11 KB
# pretty-printed; a batch the schema accepts must never be refused for its size.
MAX_BATCH_BODY_BYTES = 16 * 1024
# 30 days in milliseconds: an attempt the phone still holds after that is not one stage.
MAX_ELAPSED_MS = 30 * 24 * 60 * 60 * 1000
MAX_SEQ = 2**31 - 1

# The chat's client event id (`UUID().uuidString` on the phone) or a fresh id per save tap.
# Kept in the phone's spelling so it joins `creator_agent_turns.client_event_id` as text.
ATTEMPT_ID_PATTERN = (
    r"^[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}$"
)
# CFBundleVersion: one to three period-separated integers.
CLIENT_BUILD_PATTERN = r"^[0-9]{1,9}(\.[0-9]{1,9}){0,2}$"
# CFBundleShortVersionString: the same shape, shorter parts.
CLIENT_VERSION_PATTERN = r"^[0-9]{1,4}(\.[0-9]{1,4}){0,2}$"


class ClientStageEventIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_id: UUID
    attempt_id: str = Field(max_length=36, pattern=ATTEMPT_ID_PATTERN)
    stage: Stage
    code: Code
    thread_id: UUID | None = None
    job_id: UUID | None = None
    client_build: str = Field(max_length=29, pattern=CLIENT_BUILD_PATTERN)
    client_version: str = Field(max_length=14, pattern=CLIENT_VERSION_PATTERN)
    # The phone's clock, kept as it said; the server stores its own receipt time beside it.
    occurred_at: AwareDatetime
    # Since the attempt's first event, on the phone's monotonic clock: durations come from
    # here, never from comparing phone time with server time.
    elapsed_ms: int = Field(ge=0, le=MAX_ELAPSED_MS)
    seq: int = Field(ge=0, le=MAX_SEQ)
    http_status: int | None = Field(default=None, ge=100, le=599)

    @model_validator(mode="after")
    def code_belongs_to_stage(self) -> ClientStageEventIn:
        if self.code not in STAGE_CODES[self.stage]:
            raise ValueError(f"{self.code!r} is not a {self.stage} code")
        return self


class ClientStageEventBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    events: list[ClientStageEventIn] = Field(min_length=1, max_length=MAX_BATCH_EVENTS)
