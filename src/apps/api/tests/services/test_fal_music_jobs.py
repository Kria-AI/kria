"""Quote and price rules for generated instrumentals (KRI-1825). No provider call."""

from __future__ import annotations

from decimal import Decimal

import pytest

from app.services.fal_music_jobs import (
    ELEVENLABS_MUSIC_V25,
    MusicJobRefused,
    quote_music_job,
    quote_payload_for_picture,
)
from app.services.instrumentals import LONDON_AWAY_PROMPT


def test_london_away_quote_is_priced_and_never_free() -> None:
    payload = quote_payload_for_picture(picture_duration_s=36.0, prompt=LONDON_AWAY_PROMPT)
    assert payload == {
        "prompt": LONDON_AWAY_PROMPT,
        "music_length_ms": 36000,
        "force_instrumental": True,
        "output_format": "mp3_44100_192",
    }
    quote = quote_music_job(ELEVENLABS_MUSIC_V25, payload)
    assert quote.estimate_usd == Decimal("0.60")
    assert quote.estimate_usd > 0
    assert quote.price_version


@pytest.mark.parametrize(
    "payload",
    [
        {
            "prompt": LONDON_AWAY_PROMPT,
            "music_length_ms": 36000,
            "force_instrumental": False,
            "output_format": "mp3_44100_192",
        },
        {
            "prompt": LONDON_AWAY_PROMPT,
            "music_length_ms": 36000,
            "force_instrumental": True,
            "output_format": "mp3_44100_128",
        },
        {
            "prompt": "",
            "music_length_ms": 36000,
            "force_instrumental": True,
            "output_format": "mp3_44100_192",
        },
        {
            "prompt": LONDON_AWAY_PROMPT,
            "music_length_ms": 36000.0,
            "force_instrumental": True,
            "output_format": "mp3_44100_192",
        },
    ],
)
def test_unpriced_music_request_is_refused(payload: dict) -> None:
    with pytest.raises(MusicJobRefused) as refused:
        quote_music_job(ELEVENLABS_MUSIC_V25, payload)
    assert refused.value.code == "unpriced"


def test_unknown_model_has_no_price() -> None:
    payload = quote_payload_for_picture(picture_duration_s=36.0, prompt=LONDON_AWAY_PROMPT)
    with pytest.raises(MusicJobRefused) as refused:
        quote_music_job("elevenlabs/music/unknown", payload)
    assert refused.value.code == "unpriced"


def test_generation_waits_for_picture_timing() -> None:
    with pytest.raises(MusicJobRefused) as refused:
        quote_payload_for_picture(picture_duration_s=0, prompt=LONDON_AWAY_PROMPT)
    assert refused.value.code == "timing_unknown"
