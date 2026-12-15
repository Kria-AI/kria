"""Shared fakes for the speech-driven writers' photo tests: pool photos and their binder."""

from __future__ import annotations

import uuid
from typing import Any

from app.pipeline.unified_montage import UnifiedClip
from app.services.phone_sources import PhoneVisualBinding

ROW_IDS = (
    "11111111-1111-4111-8111-111111111111",
    "22222222-2222-4222-8222-222222222222",
)


def pool_photos(user_id: Any, count: int = 2) -> list[UnifiedClip]:
    """The item's ready Visuals photos, as `_load_unified_montage_visuals` returns them."""
    return [
        UnifiedClip(
            media_id=ROW_IDS[index],
            proxy_path=f"users/{user_id}/plan/i/pool/p{index}.jpg",
            generation="17",
            duration_s=0.0,
            lane="asset",
            kind="image",
            manifest_id=f"asset-{ROW_IDS[index]}",
            aspect=1.0,
        )
        for index in range(count)
    ]


def pool_video(user_id: Any, row_id: str = "33333333-3333-4333-8333-333333333333") -> UnifiedClip:
    """The item's ready Visuals video, as `_load_unified_montage_visuals` returns it."""
    return UnifiedClip(
        media_id=row_id,
        proxy_path=f"users/{user_id}/plan/i/pool/v.mp4",
        generation="17",
        duration_s=6.0,
        lane="asset",
        kind="video",
        manifest_id=f"asset-{row_id}",
        aspect=0.5625,
    )


def fake_bind(*, job_id: str, pins: dict[str, tuple[str, str, str]], **_kw: Any):
    """`bind_phone_visual_assets` over the pins, as the receipt rows it would pin (no bytes)."""
    del job_id
    return tuple(
        PhoneVisualBinding(
            media_id=media_id,
            gcs_path=path,
            generation=generation,
            sha256="e" * 64,
            byte_count=2048,
            kind="image",
        )
        for media_id, (_kind, path, generation) in pins.items()
    )


def new_job_id() -> str:
    return str(uuid.uuid4())
