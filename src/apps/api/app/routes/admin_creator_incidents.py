"""Repeat failures grouped by stage + stable code, refreshed on a timer (KRI-1809).

Read-only: every request runs in a READ ONLY transaction with a statement timeout. Responses carry
ids, support codes, kinds, codes, counts and times only. Read with
`python scripts/admin.py --prod GET creators/incidents`.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.routes.admin import _require_admin
from app.services import creator_incidents as ci
from app.services.creator_incident_tickets import related_ticket

router = APIRouter(dependencies=[Depends(_require_admin)])
DB = Annotated[AsyncSession, Depends(get_db)]
Kind = Literal["refusal", "terminal_failure", "stalled", "contradiction"]
Days = Annotated[int, Query(ge=1, le=ci.RETENTION_DAYS)]


class Freshness(BaseModel):
    enabled: bool
    last_run_at: datetime | None
    seconds_since_last_run: int | None
    first_run_at: datetime | None
    caught_up: bool | None
    lag_seconds: int | None
    errors: int | None
    last_summary: dict[str, Any]


class IncidentGroup(BaseModel):
    kind: str
    stage: str
    code: str
    creators: int
    attempts: int
    open: int
    recovered: int
    first_seen: datetime
    last_seen: datetime
    evidence: list[str]
    related_ticket: str | None
    repeated: bool


class IncidentList(BaseModel):
    freshness: Freshness
    status: str
    days: int
    groups: list[IncidentGroup]
    seen_once: list[IncidentGroup]
    set_aside: dict[str, int]
    set_aside_capped: bool
    weak_pairs: int
    unmapped_groups: int
    truncated: bool
    definitions: dict[str, str]


class GroupCreator(BaseModel):
    user_id: str
    support_code: str
    attempts: int
    open: int
    recovered: int
    projects: int
    codes: list[str]
    first_seen: datetime
    last_seen: datetime


class GroupIncident(BaseModel):
    id: str
    user_id: str
    project_key: str
    kind: str
    code: str
    source_kind: str
    source_id: str
    occurred_at: datetime
    recovered_at: datetime | None
    recovered_by: str | None
    evidence: str
    same_event: bool


class GroupDetail(BaseModel):
    freshness: Freshness
    kind: str | None
    stage: str
    code: str
    related_ticket: str | None
    creators: list[GroupCreator]
    incidents: list[GroupIncident]
    truncated: bool


async def _window(db: AsyncSession, days: int, kind: str | None, include_staff: bool):
    await ci.read_only(db)
    now = await db.scalar(select(func.now()))
    rows, truncated = await ci.window_rows(
        db, now - timedelta(days=days), kind=kind, include_staff=include_staff
    )
    return now, rows, truncated


@router.get("", response_model=IncidentList)
async def list_incidents(
    db: DB,
    status: Literal["unresolved", "all"] = "unresolved",
    kind: Kind | None = None,
    days: Days = 30,
    include_staff: bool = False,
) -> dict[str, Any]:
    """Groups of incidents in the last `days`, and what was looked at and set aside."""
    now, rows, truncated = await _window(db, days, kind, include_staff)
    grouped = ci.group_incidents(rows, status=status)
    set_aside, capped = await ci.set_aside_counts(
        db, now - timedelta(days=days), now, include_staff=include_staff
    )
    listed = grouped["groups"] + grouped["seen_once"]
    return {
        "freshness": await ci.freshness(db, now),
        "status": status,
        "days": days,
        "groups": grouped["groups"],
        "seen_once": grouped["seen_once"],
        "set_aside": set_aside,
        "set_aside_capped": capped,
        "weak_pairs": grouped["weak_pairs"],
        "unmapped_groups": sum(g["related_ticket"] is None for g in listed),
        "truncated": truncated,
        "definitions": ci.DEFINITIONS,
    }


@router.get("/{stage}/{code}", response_model=GroupDetail)
async def group_detail(
    stage: str,
    code: str,
    db: DB,
    kind: Kind | None = None,
    days: Days = 30,
    include_staff: bool = False,
) -> dict[str, Any]:
    """The creators and incidents in one group (`code` is the group code, e.g. `editor_*`)."""
    now, rows, truncated = await _window(db, days, None, include_staff)
    paired, _ = ci.pair_same_events(rows)
    members = [
        r
        for r in rows
        if r["stage"] == stage
        and ci.group_code(r["code"]) == code
        and (kind is None or r["kind"] == kind)
    ]
    if not members:
        raise HTTPException(status_code=404, detail="No incidents in this group")
    by_creator: dict[Any, list[dict[str, Any]]] = defaultdict(list)
    for r in members:
        if r["id"] not in paired:
            by_creator[r["creator_id"]].append(r)
    creators = [
        {
            "user_id": str(creator),
            "support_code": ci.support_code(creator),
            "attempts": len(own),
            "open": sum(r["recovered_at"] is None for r in own),
            "recovered": sum(r["recovered_at"] is not None for r in own),
            "projects": len({r["project_key"] for r in own}),
            "codes": sorted({r["code"] for r in own}),
            "first_seen": min(r["occurred_at"] for r in own),
            "last_seen": max(r["occurred_at"] for r in own),
        }
        for creator, own in by_creator.items()
    ]
    return {
        "freshness": await ci.freshness(db, now),
        "kind": kind,
        "stage": stage,
        "code": code,
        "related_ticket": related_ticket(code),
        "creators": sorted(creators, key=lambda c: (-c["open"], -c["attempts"], c["user_id"])),
        "incidents": [
            {
                "id": str(r["id"]),
                "user_id": str(r["creator_id"]),
                "project_key": r["project_key"],
                "kind": r["kind"],
                "code": r["code"],
                "source_kind": r["source_kind"],
                "source_id": str(r["source_id"]),
                "occurred_at": r["occurred_at"],
                "recovered_at": r["recovered_at"],
                "recovered_by": r["recovered_by"],
                "evidence": r["evidence"],
                "same_event": r["id"] in paired,
            }
            for r in members
        ],
        "truncated": truncated,
    }
