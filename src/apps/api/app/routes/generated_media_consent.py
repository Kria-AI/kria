"""GET/POST /me/generated-media-consent (KRI-1837).

Strict auth only: the user comes from the validated session, never from a client parameter.
"""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import CurrentUser
from app.database import get_db
from app.models import User
from app.services.generated_media_consent import (
    CONSENT_VERSION_MISMATCH_CODE,
    GENERATED_MEDIA_CONSENT_VERSION,
    has_accepted_current_notice,
)

router = APIRouter()


class GeneratedMediaConsentAccept(BaseModel):
    version: str


class GeneratedMediaConsentState(BaseModel):
    accepted: bool
    version: str
    accepted_version: str | None
    accepted_at: str | None


def _state(user: User) -> GeneratedMediaConsentState:
    at = user.generated_media_consent_at
    return GeneratedMediaConsentState(
        accepted=has_accepted_current_notice(user),
        version=GENERATED_MEDIA_CONSENT_VERSION,
        accepted_version=user.generated_media_consent_version,
        accepted_at=at.isoformat() if at else None,
    )


@router.get("/generated-media-consent", response_model=GeneratedMediaConsentState)
async def get_generated_media_consent(user: CurrentUser) -> GeneratedMediaConsentState:
    return _state(user)


@router.post("/generated-media-consent", response_model=GeneratedMediaConsentState)
async def accept_generated_media_consent(
    body: GeneratedMediaConsentAccept,
    user: CurrentUser,
    db: AsyncSession = Depends(get_db),
) -> GeneratedMediaConsentState:
    if body.version != GENERATED_MEDIA_CONSENT_VERSION:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": CONSENT_VERSION_MISMATCH_CODE},
        )
    if not has_accepted_current_notice(user):
        # A repeat accept keeps the original timestamp, so the audit trail shows first acceptance.
        await db.execute(
            update(User)
            .where(
                User.id == user.id,
                User.generated_media_consent_version.is_distinct_from(
                    GENERATED_MEDIA_CONSENT_VERSION
                ),
            )
            .values(
                generated_media_consent_version=GENERATED_MEDIA_CONSENT_VERSION,
                generated_media_consent_at=datetime.now(UTC),
            )
        )
        await db.commit()
        await db.refresh(user)
    return _state(user)
