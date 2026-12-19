"""Generated-media notice gate (KRI-1837).

A creator must accept the current notice before anything derived from their footage goes to the
generated-media vendor. `require_generated_media_consent` is the only way to get a
`ConsentedCreator`, and the vendor transport accepts nothing else, so the gate cannot be skipped
by forgetting a check at a call site.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field

from fastapi import HTTPException, status

from app.models import User

GENERATED_MEDIA_CONSENT_VERSION = "2026-12-16"
CONSENT_REQUIRED_CODE = "generated_media_consent_required"
CONSENT_VERSION_MISMATCH_CODE = "generated_media_consent_version_mismatch"

_MINT = object()


@dataclass(frozen=True, slots=True)
class ConsentedCreator:
    """Proof that this creator accepted the current notice. Mint it only through the gate."""

    user_id: uuid.UUID
    consent_version: str
    _mint: object = field(repr=False, compare=False)

    def __post_init__(self) -> None:
        if self._mint is not _MINT:
            raise TypeError("ConsentedCreator comes from require_generated_media_consent")


def has_accepted_current_notice(user: User) -> bool:
    return user.generated_media_consent_version == GENERATED_MEDIA_CONSENT_VERSION


def require_generated_media_consent(user: User) -> ConsentedCreator:
    if not has_accepted_current_notice(user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": CONSENT_REQUIRED_CODE},
        )
    return ConsentedCreator(user.id, GENERATED_MEDIA_CONSENT_VERSION, _MINT)
