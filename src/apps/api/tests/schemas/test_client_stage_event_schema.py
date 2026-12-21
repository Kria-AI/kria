"""KRI-1810: a phone stage event carries codes, ids and numbers, never text the creator wrote.

The privacy promise is the schema itself: a field that can hold free text would carry prompt
text sooner or later (the render-failure route's 2000-character detail is the example not to
repeat). These tests read the published request schema, so a field added later fails here.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.schemas.client_stage_events import (
    MAX_BATCH_BODY_BYTES,
    MAX_BATCH_EVENTS,
    STAGE_CODES,
    ClientStageEventBatch,
    ClientStageEventIn,
)

RUNBOOK = Path(__file__).resolve().parents[5] / "docs" / "runbooks" / "client-stage-events.md"
_ID_FORMATS = {"uuid", "date-time"}


def _event(**overrides) -> dict:
    event = {
        "event_id": str(uuid.uuid4()),
        "attempt_id": str(uuid.uuid4()).upper(),
        "stage": "submit",
        "code": "tapped",
        "client_build": "1912",
        "client_version": "1.4",
        "occurred_at": "2026-12-19T10:00:00Z",
        "elapsed_ms": 0,
        "seq": 0,
    }
    event.update(overrides)
    return event


def _free_text_fields(schema: dict) -> list[str]:
    """Every property that could hold a string the creator typed."""

    offenders = []
    for name, prop in schema["properties"].items():
        options = prop.get("anyOf", [prop])
        for option in options:
            kind = option.get("type")
            if kind in {"integer", "null"}:
                continue
            if "enum" in option or "const" in option or option.get("format") in _ID_FORMATS:
                continue
            if kind == "string" and option.get("pattern") and option.get("maxLength"):
                continue
            offenders.append(f"{name}: {option}")
    return offenders


def test_the_event_schema_has_no_free_text() -> None:
    schema = ClientStageEventIn.model_json_schema()

    assert schema.get("additionalProperties") is False
    assert _free_text_fields(schema) == []


def test_the_batch_holds_only_events_and_nothing_else() -> None:
    schema = ClientStageEventBatch.model_json_schema()

    assert schema.get("additionalProperties") is False
    assert set(schema["properties"]) == {"events"}
    assert schema["properties"]["events"]["maxItems"] == MAX_BATCH_EVENTS == 20


@pytest.mark.parametrize(
    "overrides",
    [
        pytest.param({"message": "make it pop"}, id="extra-field"),
        pytest.param({"code": "make_it_pop"}, id="unknown-code"),
        pytest.param({"stage": "submit", "code": "saved"}, id="code-from-another-stage"),
        pytest.param({"stage": "upload"}, id="unknown-stage"),
        pytest.param({"attempt_id": "make it pop"}, id="text-as-attempt-id"),
        pytest.param({"client_build": "1912 make it pop"}, id="text-in-build"),
        pytest.param({"client_version": "1.4 beta"}, id="text-in-version"),
        pytest.param({"occurred_at": "2026-12-19T10:00:00"}, id="phone-time-without-zone"),
        pytest.param({"elapsed_ms": -1}, id="negative-elapsed"),
        pytest.param({"http_status": 42}, id="not-an-http-status"),
    ],
)
def test_anything_outside_the_closed_vocabulary_is_refused(overrides: dict) -> None:
    with pytest.raises(ValidationError):
        ClientStageEventIn.model_validate(_event(**overrides))


def test_each_stage_accepts_exactly_its_own_codes() -> None:
    every_code = set().union(*STAGE_CODES.values())
    for stage, codes in STAGE_CODES.items():
        for code in codes:
            ClientStageEventIn.model_validate(_event(stage=stage, code=code))
        for code in every_code - codes:
            with pytest.raises(ValidationError):
                ClientStageEventIn.model_validate(_event(stage=stage, code=code))


def test_a_batch_of_twenty_one_is_refused() -> None:
    with pytest.raises(ValidationError):
        ClientStageEventBatch.model_validate({"events": [_event() for _ in range(21)]})
    with pytest.raises(ValidationError):
        ClientStageEventBatch.model_validate({"events": []})


def test_the_largest_valid_batch_fits_the_body_cap() -> None:
    """The phone must never be refused for a batch the schema accepts."""

    longest_code = max((code for codes in STAGE_CODES.values() for code in codes), key=len)
    stage = next(stage for stage, codes in STAGE_CODES.items() if longest_code in codes)
    event = _event(
        stage=stage,
        code=longest_code,
        thread_id=str(uuid.uuid4()),
        job_id=str(uuid.uuid4()),
        client_build="999999999.999999999.999999999",
        client_version="9999.9999.9999",
        occurred_at=datetime(2026, 12, 19, 23, 59, 59, 999999, tzinfo=UTC).isoformat(),
        elapsed_ms=2_592_000_000,
        seq=2_147_483_647,
        http_status=599,
    )
    batch = {"events": [{**event, "event_id": str(uuid.uuid4())} for _ in range(MAX_BATCH_EVENTS)]}
    ClientStageEventBatch.model_validate(batch)

    # Pretty-printed with escaped slashes: an encoder's worst case, not compact JSON.
    body = json.dumps(batch, indent=2).replace("/", "\\/").encode()
    assert len(body) <= MAX_BATCH_BODY_BYTES


def test_the_runbook_lists_every_code() -> None:
    """The runbook is the one place a reader finds the vocabulary; it may not fall behind."""

    text = RUNBOOK.read_text(encoding="utf-8")
    for stage, codes in STAGE_CODES.items():
        assert f"`{stage}`" in text
        for code in codes:
            assert f"`{code}`" in text, f"{stage}/{code} missing from {RUNBOOK.name}"
