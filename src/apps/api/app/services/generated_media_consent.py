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
from app.services.client_protocol import CLIP_EDITS_FEATURE, current_client_features

# A prompt and up to two still frames are sent.
GENERATED_MEDIA_CONSENT_VERSION = "2026-12-16"
# As above, and a few silent seconds of her own footage when she asks to change them.
FOOTAGE_CONSENT_VERSION = "2026-12-29"
_COVERS_FRAMES = frozenset({GENERATED_MEDIA_CONSENT_VERSION, FOOTAGE_CONSENT_VERSION})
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


def notice_shown() -> str:
    """The notice the calling app shows. An app that does not name the feature has the older one."""
    if CLIP_EDITS_FEATURE in current_client_features():
        return FOOTAGE_CONSENT_VERSION
    return GENERATED_MEDIA_CONSENT_VERSION


def accepted_notice(user: User, wanted: str) -> bool:
    """The newer notice says everything the older one does."""
    accepted = user.generated_media_consent_version
    return accepted == wanted or (
        wanted == GENERATED_MEDIA_CONSENT_VERSION and accepted == FOOTAGE_CONSENT_VERSION
    )


def has_accepted_current_notice(user: User) -> bool:
    return user.generated_media_consent_version in _COVERS_FRAMES


def require_generated_media_consent(user: User) -> ConsentedCreator:
    """For a prompt, still frames or music."""
    if not has_accepted_current_notice(user):
        raise _required()
    return ConsentedCreator(user.id, user.generated_media_consent_version, _MINT)


def require_footage_consent(user: User) -> ConsentedCreator:
    """For a piece of her own footage."""
    if user.generated_media_consent_version != FOOTAGE_CONSENT_VERSION:
        raise _required()
    return ConsentedCreator(user.id, FOOTAGE_CONSENT_VERSION, _MINT)


def _required() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_403_FORBIDDEN, detail={"code": CONSENT_REQUIRED_CODE}
    )
