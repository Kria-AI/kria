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
from app.services.client_protocol import (
    CLIP_EDITS_FEATURE,
    LONG_CLIP_EDITS_FEATURE,
    current_client_features,
)

# A prompt and up to two still frames are sent.
GENERATED_MEDIA_CONSENT_VERSION = "2026-12-16"
# As above, and up to five silent seconds of a clip she asks to change.
FOOTAGE_CONSENT_VERSION = "2026-12-29"
# As above, and the whole clip, without sound.
LONG_FOOTAGE_CONSENT_VERSION = "2027-01-01"
SHORT_NOTICE_S = 5
# Each notice says everything the ones before it do.
_NOTICES = (
    GENERATED_MEDIA_CONSENT_VERSION,
    FOOTAGE_CONSENT_VERSION,
    LONG_FOOTAGE_CONSENT_VERSION,
)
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
    """The notice the calling app shows. An app that does not name the feature has an older one."""
    features = current_client_features()
    if LONG_CLIP_EDITS_FEATURE in features:
        return LONG_FOOTAGE_CONSENT_VERSION
    if CLIP_EDITS_FEATURE in features:
        return FOOTAGE_CONSENT_VERSION
    return GENERATED_MEDIA_CONSENT_VERSION


def notices_from(wanted: str) -> tuple[str, ...]:
    """The notices that say what ``wanted`` says."""
    return _NOTICES[_NOTICES.index(wanted) :]


def accepted_notice(user: User, wanted: str) -> bool:
    return user.generated_media_consent_version in notices_from(wanted)


def has_accepted_current_notice(user: User) -> bool:
    return accepted_notice(user, GENERATED_MEDIA_CONSENT_VERSION)


def longest_footage_s(user: User) -> int | None:
    """How much of one clip her notice lets us send. None: all of it."""
    return None if accepted_notice(user, LONG_FOOTAGE_CONSENT_VERSION) else SHORT_NOTICE_S


def require_generated_media_consent(user: User) -> ConsentedCreator:
    """For a prompt, still frames or music."""
    if not has_accepted_current_notice(user):
        raise _required()
    return ConsentedCreator(user.id, user.generated_media_consent_version, _MINT)


def require_footage_consent(user: User, seconds: float = 0) -> ConsentedCreator:
    """For a piece of her own footage that lasts ``seconds``."""
    wanted = FOOTAGE_CONSENT_VERSION if seconds <= SHORT_NOTICE_S else LONG_FOOTAGE_CONSENT_VERSION
    if not accepted_notice(user, wanted):
        raise _required()
    return ConsentedCreator(user.id, user.generated_media_consent_version, _MINT)


def _required() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_403_FORBIDDEN, detail={"code": CONSENT_REQUIRED_CODE}
    )
