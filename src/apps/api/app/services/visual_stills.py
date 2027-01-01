"""One small picture of a shot as the video shows it, for the cards of `visual_asks.py` and
`visual_ideas.py` (docs/pipelines/visual-asks.md, row V5).

It is stored beside the pieces of footage under the owner's folder of the video, named by the
footage it shows, so the same shot is stored once and goes with the account. A card
without one still works.
"""

from __future__ import annotations

import hashlib
import io
import json
import tempfile
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

import structlog
from PIL import Image

from app import storage
from app.pipeline import boundary_pictures
from app.services import illustrated_intro as intro
from app.services import transitions

if TYPE_CHECKING:
    from app.services.visual_asks import Seat

log = structlog.get_logger(__name__)

SHORT_SIDE = 432
_URL_MINUTES = 60


def drawn(
    studio: transitions._Studio,
    place: Seat,
    short_side: int = SHORT_SIDE,
    *,
    at_s: float | None = None,
) -> Image.Image:
    """The clip ``at_s`` after its start, else the middle of what a change would cover, in the crop
    the video shows."""
    from app.services.visual_asks import covers  # noqa: PLC0415

    [frame] = studio.read(
        place.media_id, [place.source_s(covers(place) / 2 if at_s is None else at_s)]
    )
    size = boundary_pictures.size_for(intro._CANVAS[place.canvas], short_side)
    crop = intro._within(place.crop, (frame.shape[1], frame.shape[0]), place.canvas)
    shown = {
        "canvas": size,
        "source_crop": {key: getattr(crop, key) for key in ("x", "y", "width", "height")},
    }
    return Image.fromarray(boundary_pictures.draw(frame, shown, size))


def keep(owner_id: uuid.UUID, item_id: uuid.UUID, place: Seat, picture: Image.Image) -> str | None:
    """Stores the picture and answers its path. None: not stored, which is no reason to stop."""
    from app.services.visual_asks import covers  # noqa: PLC0415

    named = json.dumps([place.footage, round(covers(place), 3)])
    name = hashlib.sha256(named.encode()).hexdigest()
    return save(f"users/{owner_id}/plan/{item_id}/pool/stills/{name}.jpg", picture)


def save(path: str, picture: Image.Image) -> str | None:
    """``path`` once the picture is there. None: not stored."""
    out = io.BytesIO()
    picture.save(out, format="JPEG", quality=85)
    try:
        with tempfile.TemporaryDirectory(prefix="visual-still-") as folder:
            local = Path(folder) / "still.jpg"
            local.write_bytes(out.getvalue())
            storage.upload_local_file(str(local), path, "image/jpeg")
    except Exception as exc:  # noqa: BLE001 - a card shows without a picture
        log.warning("visual_stills.not_stored", error=type(exc).__name__)
        return None
    return path


def of_shot(
    owner_id: uuid.UUID, item_id: uuid.UUID, place: Seat, file: transitions._File | None
) -> str | None:
    """Draws and stores one shot's picture. Holds no database connection: reading is slow."""
    if file is None:
        return None
    try:
        with tempfile.TemporaryDirectory(prefix="visual-still-") as folder:
            files = {place.media_id: file}
            studio = transitions._Studio(files, Path(folder), None, looking=True)
            return keep(owner_id, item_id, place, drawn(studio, place))
    except Exception as exc:  # noqa: BLE001 - a card shows without a picture
        log.warning("visual_stills.not_drawn", error=type(exc).__name__)
        return None


def original(place: Seat, file: transitions._File, short_side: int) -> Image.Image:
    """The same picture as the still, larger and from the footage itself. Raises when it cannot be
    read."""
    with tempfile.TemporaryDirectory(prefix="visual-still-") as folder:
        studio = transitions._Studio({place.media_id: file}, Path(folder), None)
        return drawn(studio, place, short_side)


def photo(file: transitions._File) -> bytes:
    """A whole photo of hers, as JPEG, for a model that takes its look. Raises when it cannot be
    read."""
    with tempfile.TemporaryDirectory(prefix="visual-still-") as folder:
        studio = transitions._Studio({"photo": file}, Path(folder), None, looking=True)
        [frame] = studio.read("photo", [0.0])
    picture = Image.fromarray(frame)
    picture.thumbnail((1024, 1024), Image.LANCZOS)
    out = io.BytesIO()
    picture.convert("RGB").save(out, format="JPEG", quality=90)
    return out.getvalue()


def url(path: Any) -> str | None:
    """A link to a stored file that works for an hour."""
    if not isinstance(path, str) or not path:
        return None
    try:
        return storage.signed_get_url(path, _URL_MINUTES)
    except Exception as exc:  # noqa: BLE001 - a card shows without a picture
        log.warning("visual_stills.no_link", error=type(exc).__name__)
        return None
