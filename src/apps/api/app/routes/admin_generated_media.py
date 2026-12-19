"""GET /admin/generated-media/{id}: what one generated asset cost and became (KRI-1818).

Never add a media link or storage path here.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models import GeneratedMediaOperation
from app.routes.admin import _require_admin

router = APIRouter()


class AdminGeneratedMedia(BaseModel):
    id: uuid.UUID
    capability: str
    state: str
    failure_code: str | None
    model: str | None
    take_key: str | None
    approved_digest: str | None
    provider_request_id: str | None
    price_version: str | None
    estimate_usd: float | None
    actual_usd: float | None
    actual_is_estimate: bool  # fal never said what it charged
    ledger_status: str | None
    content_sha256: str | None
    original_sha256: str | None
    duration_s: float | None
    created_at: datetime
    updated_at: datetime


@router.get(
    "/{operation_id}", response_model=AdminGeneratedMedia, dependencies=[Depends(_require_admin)]
)
async def generated_media_operation(
    operation_id: uuid.UUID, db: AsyncSession = Depends(get_db)
) -> AdminGeneratedMedia:
    operation = await db.get(GeneratedMediaOperation, operation_id)
    if operation is None:
        raise HTTPException(404, "Generated media not found")
    ledger_status = await db.scalar(
        text("SELECT status FROM ai_cost_reservations WHERE id = :id"),
        {"id": operation.reservation_id},
    )
    fields = set(AdminGeneratedMedia.model_fields) - {"ledger_status", "actual_is_estimate"}
    return AdminGeneratedMedia(
        **{name: getattr(operation, name) for name in fields},
        ledger_status=ledger_status,
        actual_is_estimate=operation.request_metadata.get("actual_is_estimate", False),
    )
