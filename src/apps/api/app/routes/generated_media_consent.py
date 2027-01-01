"""GET/POST /me/generated-media-consent (KRI-1837).

Strict auth only: the user comes from the validated session, never from a client parameter.
"""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import or_, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import CurrentUser
from app.database import get_db
from app.models import User
from app.services.generated_media_consent import (
    CONSENT_VERSION_MISMATCH_CODE,
    accepted_notice,
    notice_shown,
    notices_from,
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
    at, shown = user.generated_media_consent_at, notice_shown()
    accepted = accepted_notice(user, shown)
    return GeneratedMediaConsentState(
        accepted=accepted,
        version=shown,
        # An app knows only its own notice, so a newer one she accepted reads as that.
        accepted_version=shown if accepted else user.generated_media_consent_version,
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
    shown = notice_shown()
    if body.version != shown:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": CONSENT_VERSION_MISMATCH_CODE},
        )
    if not accepted_notice(user, shown):
        # A repeat accept keeps the original timestamp, so the audit trail shows first acceptance.
        await db.execute(
            update(User)
            .where(
                User.id == user.id,
                # Another request may have accepted a newer notice meanwhile.
                or_(
                    User.generated_media_consent_version.is_(None),
                    User.generated_media_consent_version.not_in(notices_from(shown)),
                ),
            )
            .values(
                generated_media_consent_version=shown,
                generated_media_consent_at=datetime.now(UTC),
            )
        )
        await db.commit()
        await db.refresh(user)
    return _state(user)
