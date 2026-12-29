"""The fake fal server for tests. It lives in `app/` because a dev stack runs the same one."""

from app.services.fal_fake import (
    FAKE_FAL_KEY,
    FakeFal,
    fake_clip,
    fake_instrumental,
    fake_two_frame_clip,
    truncated_clip,
)

__all__ = [
    "FAKE_FAL_KEY",
    "FakeFal",
    "fake_clip",
    "fake_instrumental",
    "fake_two_frame_clip",
    "truncated_clip",
]
