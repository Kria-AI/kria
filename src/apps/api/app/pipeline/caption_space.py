"""Optional phrase placement on the existing editable caption track."""

from app.pipeline.caption_legibility import band_coverage, edge_maps
from app.pipeline.phone_text_style import _overlap


def _phrases(cues):
    # Keep rapid cue splits together. Only reconsider after a breath or sentence.
    group = []
    for cue in cues:
        if not str(cue.get("text") or "").strip():
            continue
        if group and (
            float(cue["start_s"]) - float(group[-1]["end_s"]) >= 0.4
            or str(group[-1]["text"]).rstrip().endswith((".", "?", "!", "…"))
        ):
            yield group
            group = []
        group.append(cue)
    if group:
        yield group


def phrase_positions(cues, frames, obstacles, pictures, *, measure, home):
    """Try one emphasis per several seconds. Prefer headroom, return to the usual lane
    between accents. A busy or unsampled shot keeps its original captions."""
    maps = [(f, edge_maps(f.pixels, f.width, f.height)) for f in frames]
    result = {}
    next_accent = 0.0
    for group in _phrases(cues):
        start, end = float(group[0]["start_s"]), float(group[-1]["end_s"])
        if start < next_accent or end - start < 0.8 or any(not c.get("id") for c in group):
            continue
        if any(p["start_s"] < end and start < p["end_s"] for p in pictures):
            continue
        active = [m for f, m in maps if f.start_s < end and start < f.end_s]
        if not active or any(
            not any(f.start_s < c["end_s"] and c["start_s"] < f.end_s for f in frames)
            for c in group
        ):
            continue
        blocked = [
            item["box"] if isinstance(item, dict) else item
            for item in obstacles
            if not isinstance(item, dict)
            or (item.get("start_s", 0) < end and start < item.get("end_s", end))
        ]
        try:
            boxes = [measure(str(c["text"])) for c in group]
        except (ValueError, TypeError, RuntimeError):
            continue
        # Use the largest line envelope, with breathing room around ink and faces.
        w = max(b[2] - b[0] for b in boxes) / 2 + 0.02
        h = max(b[3] - b[1] for b in boxes) / 2 + 0.02
        choices = []
        for x, y in ((0.5, 0.22), (0.32, 0.28), (0.64, 0.28), (0.32, 0.59), (0.64, 0.59)):
            rect = (x - w, y - h, x + w, y + h)
            if rect[0] < 0.05 or rect[2] > 0.9 or rect[1] < 0.11 or rect[3] > 0.77:
                continue
            if any(_overlap(rect, b) for b in blocked):
                continue
            weak, strong = band_coverage(active, rect)
            if strong < 0.5 and weak < 0.9:
                choices.append((strong, weak, x, y))
        if choices:
            _, _, x, y = min(choices, key=lambda option: option[:2])
            if (x, y) != home:
                for cue in group:
                    result[cue["id"]] = {"position_x_frac": x, "position_y_frac": y}
                next_accent = max(start + 5.0, end + 1.5)
    return result
