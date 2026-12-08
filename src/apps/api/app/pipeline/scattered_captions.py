"""Opt-in progressive captions. Speech stays sequential, only displayed ink overlaps."""

from collections import Counter

from app.pipeline.caption_legibility import band_coverage, edge_maps
from app.pipeline.phone_text_style import _overlap


def _chunks(tokens, words, end, mode):
    # Prefer breaths and punctuation to arbitrary word counts. Keep short linking
    # words with their phrase, and leave enough reading time for the final line.
    n = len(tokens)
    # Store only the next break at each word, so long takes use linear memory.
    best = {n: (0, n)}
    for i in reversed(range(n)):
        choices = []
        for j in range(i + 1, min(i + 5, n) + 1):
            piece = tokens[i:j]
            text = " ".join(piece)
            duration = (words[j]["start_s"] if j < n else end) - words[i]["start_s"]
            target = {"headline": 14, "scatter": 9, "cascade": 12}[mode]
            cost = 1 + ((len(text) - target) / 6) ** 2
            cost += 6 * (duration < 0.34) + 4 * (duration > 1.65)
            cost += 3 * sum(t.endswith((",", ":", ";")) for t in piece[:-1])
            cost += 5 * sum(
                b["start_s"] - a["end_s"] > 0.3 for a, b in zip(words[i : j - 1], words[i + 1 : j])
            )
            cost += 3 * (len(piece) > 1 and any(t[:1].isdigit() for t in piece))
            if j < n:
                cost -= 2 * (
                    piece[-1].endswith((",", ":", ";"))
                    or words[j]["start_s"] - words[j - 1]["end_s"] > 0.22
                )
                cost += 2 * (
                    len(piece[-1]) <= 3
                    and not piece[-1][:1].isdigit()
                    and not piece[-1].endswith(",")
                )
            choices.append((cost + best[j][0], j))
        best[i] = min(choices, key=lambda pair: pair[0])
    result = []
    i = 0
    while i < n:
        j = best[i][1]
        result.append(tokens[i:j])
        i = j
    return result


# This is a ceiling, never a quota. A plain transcript can have no accents at all.
MIXED_ACCENTS_PER_MINUTE = 5


def start_of_breath(previous, part):
    words = previous.get("words")
    return bool(words and part["start_s"] - words[-1]["end_s"] >= 0.3)


def _select_accents(parts):
    """Rank spoken lists, quantities, recurring names and a repeated closing thought."""
    if not parts:
        return []
    tokens = [[t.strip(".,!?:;…") for t in str(p.get("text") or "").split()] for p in parts]
    counts = Counter(t for line in tokens for t in line)
    candidates = []
    seen_names = set()
    for i, (part, line) in enumerate(zip(parts, tokens, strict=True)):
        if not line or not part.get("words"):
            continue
        number = max((sum(c.isdigit() for c in t) for t in line), default=0)
        if number >= 2:
            # Keep a short unit with the figure as it is spoken.
            n = 1
            if (
                len(line) == 1
                and not part["text"].endswith((".", "?", "!", "…"))
                and i + 1 < len(parts)
                and parts[i + 1].get("words")
                and len(tokens[i + 1]) == 1
                and parts[i + 1]["start_s"] - part["end_s"] < 0.2
            ):
                n = 2
            candidates.append((100 if number >= 4 else 50, i, n))
        for name in line[1:]:
            if (
                len(name) >= 3
                and name.istitle()
                and counts[name] >= 2
                and name not in seen_names
                and len(line) <= 3
            ):
                candidates.append((80, i, 1))
                seen_names.add(name)
        if i == len(parts) - 1 and len(line) <= 3 and len(line[-1]) >= 4 and counts[line[-1]] > 1:
            candidates.append((65, i, 1))
        trio = parts[i : i + 3]
        if len(trio) != 3 or not all(c.get("words") for c in trio):
            continue
        if any(c["text"].endswith((".", "?", "!", "…")) for c in trio[:2]):
            continue
        if all(c["text"].endswith((",", ":", ";")) for c in trio[:2]):
            # Reward a list of short items and parallel phrasing over a run of clauses.
            parallel = tokens[i][0].casefold() == tokens[i + 1][0].casefold()
            # A list starts on a clause boundary, not the tail of the previous item.
            boundary = (
                i == 0
                or parts[i - 1]["text"].endswith((",", ":", ";", ".", "!", "?"))
                or start_of_breath(parts[i - 1], part)
            )
            if not boundary and not parallel:
                continue
            score = 85 if parallel else 94 - sum(len(t) for t in tokens[i : i + 3])
            candidates.append((score, i, 3))

    timed = [p for p in parts if p.get("words")]
    if not timed:
        return []
    duration = timed[-1]["end_s"] - timed[0]["start_s"]
    budget = max(1, round(duration * MIXED_ACCENTS_PER_MINUTE / 60))
    picked = []
    for _, i, n in sorted(candidates, key=lambda item: -item[0]):
        group = parts[i : i + n]
        start, end = group[0]["start_s"], group[-1]["end_s"]
        if not 0.48 <= end - start <= 3.65 or any(
            b["start_s"] - a["end_s"] > 0.4 for a, b in zip(group, group[1:])
        ):
            continue
        if any(start < b + 3.5 and end > a - 3.5 for a, b, _ in picked):
            continue
        picked.append((start, end, [c["id"] for c in group]))
        if len(picked) >= budget:
            break
    return [ids for _, _, ids in sorted(picked)]


def _mixed(cues, rows, groups, limit):
    """Restore the original sentence everywhere outside selected word boundaries."""
    eligible = {key for group in groups for key in group}
    accents = _select_accents([r if r["id"] in eligible else {**r, "words": None} for r in rows])
    selected = {key for group in accents for key in group}
    if not selected:
        return cues, []
    from app.pipeline import text_overlay_skia as skia
    from app.pipeline.phone_captions import _caption_font

    # Reserve another 6% of the canvas for side bearings and edge clearance. Pre-break
    # a regular caption when the ordinary renderer would have to break it anyway.
    face = skia._resolve_typeface_for_overlay({"font_family": "TikTok Sans Bold"}).typeface
    floor = _caption_font(face, 44)
    source_ids = {c["id"] for c in cues}
    result = []
    i = 0
    for cue in cues:
        j = i + 1
        while j < len(rows) and rows[j]["id"] not in source_ids:
            j += 1
        pieces = rows[i:j]
        i = j
        # Avoid leaving a single orphan word to the phone's last-resort width split.
        if not any(c["id"] in selected for c in pieces) and (
            len(pieces) == 1
            or skia._measure_line(floor, cue["text"], 0, shape_text=True) <= 1080 * 0.62
        ):
            result.append(cue)
            continue
        pending = None
        for piece in pieces:
            if (
                pending
                and pending["id"] in selected
                and piece["id"] not in selected
                and not pending["text"].endswith((",", ".", "!", "?"))
                and piece["text"].endswith((",", ".", "!", "?"))
                and len(pending["text"]) + len(piece["text"]) <= 18
            ):
                pending.update(
                    text=pending["text"] + " " + piece["text"],
                    end_s=piece["end_s"],
                    words=pending["words"] + piece["words"],
                )
                pending = None
            elif piece["id"] in selected:
                pending = dict(piece)
                result.append(pending)
            elif (
                pending is None
                or pending["id"] in selected
                or len(pending["text"]) + len(piece["text"]) > 22
            ):
                pending = dict(piece)
                result.append(pending)
            else:
                pending.update(
                    text=pending["text"] + " " + piece["text"],
                    end_s=piece["end_s"],
                    words=pending["words"] + piece["words"],
                )
    if len(result) > limit:
        return cues, []
    return result, _with_context(result, accents, eligible)


def _with_context(rows, accents, eligible):
    """Include the spoken setup without reaching into the preceding sentence or accent."""
    index = {r["id"]: i for i, r in enumerate(rows)}
    previous_end = None
    expanded = []
    for ids in accents:
        start = index[ids[0]]
        end = rows[index[ids[-1]]]["end_s"]
        first = start
        # Lists can take a fourth parallel clause. A name or figure gets up to two lead-in lines.
        max_lines = 4 if len(ids) == 3 else 3
        while first and start - first + len(ids) < max_lines:
            prior = rows[first - 1]
            if (
                prior["id"] not in eligible
                or prior["text"].endswith((".", "?", "!", "…"))
                or (len(ids) == 3 and not prior["text"].endswith((",", ":", ";")))
                or len(prior["text"]) > 24
                or end - prior["start_s"] > 4
                or rows[first]["start_s"] - prior["words"][-1]["end_s"] > 0.45
                or (previous_end is not None and prior["start_s"] < previous_end + 3.5)
            ):
                break
            first -= 1
        expanded.append([r["id"] for r in rows[first:start]] + ids)
        previous_end = end
    return expanded


def word_beats(cues, accents, limit, *, treatment="alternate", lane_gap=0.5):
    """Add short, audio-locked word runs between highlights in automatic captions only.

    Replacement uses ordinary single-token cues. A build holds those same cues
    together through the existing editable group, without repeating transcript text.
    """
    from app.pipeline.captions import _split_cue

    protected = {key for group in accents for key in group}
    occupied = [(c["start_s"], c["end_s"]) for c in cues if c.get("id") in protected]
    candidates = []
    lane_candidates = []
    for i, cue in enumerate(cues):
        words = cue.get("words")
        tokens = str(cue.get("text") or "").split()
        if (
            len(tokens) < 2
            or cue.get("rhythm_source")
            or not isinstance(words, list)
            or len(words) != len(tokens)
            or not isinstance(cue.get("id"), str)
            or len(cue["id"]) > 154
            or cue.get("translation")
            or cue.get("hidden_spans")
            or cue.get("size_px")
            or cue.get("smart_keep_together")
            or cue.get("smart_word_ids")
            or not all(isinstance(cue.get(k), (int, float)) for k in ("start_s", "end_s"))
        ):
            continue
        start, end = cue["start_s"], cue["end_s"]
        if end - start < 0.5 or cue["id"] in protected:
            continue
        if any(
            not isinstance(w, dict)
            or w.get("text") != token
            or not all(isinstance(w.get(k), (int, float)) for k in ("start_s", "end_s"))
            or not start <= w["start_s"] < w["end_s"] <= end
            for w, token in zip(words, tokens, strict=True)
        ):
            continue
        # Exclude rushed words, overlapping recognizer boundaries and long rests.
        if (
            abs(words[0]["start_s"] - start) > 0.08
            or end - words[-1]["end_s"] > 0.4
            or any(not 0 <= b["start_s"] - a["end_s"] <= 0.35 for a, b in zip(words, words[1:]))
        ):
            continue
        gaps = [b["start_s"] - a["start_s"] for a, b in zip(words, words[1:])] + [
            end - words[-1]["start_s"]
        ]
        # Match CaptionDisplay.Run on iPhone. Split at real word onsets, keeping
        # rushed words together and long holds inside phrases.
        offsets = [0]
        for j in range(1, len(words)):
            onset = words[j]["start_s"]
            if (
                onset - words[offsets[-1]]["start_s"] >= 0.195
                and end - onset >= 0.195
                and max(gaps[j - 1], gaps[j]) <= 0.85
            ):
                offsets.append(j)
        offsets.append(len(words))
        singles = sum(b == a + 1 for a, b in zip(offsets, offsets[1:]))
        if singles < 2:
            continue
        # Leave a full phrase after a staggered highlight before another long run.
        long_line = end - start > 1.85 or len(tokens) > 6
        follows_accent = i > 0 and cues[i - 1].get("id") in protected
        if (
            treatment == "alternate"
            and not (long_line and follows_accent)
            and not any(start < b + lane_gap and end > a - lane_gap for a, b in occupied)
        ):
            lane_candidates.append((i, offsets))
        if (
            singles != len(tokens)
            or len(tokens) > 4
            or long_line
            or any(start < b + 1.0 and end > a - 1.0 for a, b in occupied)
        ):
            continue
        # Favour complete short thoughts and evenly spoken phrases.
        rank = (cue["text"].endswith((".", "!", "?", ",", "…")), len(tokens) >= 3, min(gaps))
        candidates.append((rank, i))
    chosen = set()
    for _, i in sorted(candidates, key=lambda item: item[0], reverse=True):
        start, end = cues[i]["start_s"], cues[i]["end_s"]
        if any(start < cues[j]["end_s"] + 4.0 and end > cues[j]["start_s"] - 4.0 for j in chosen):
            continue
        chosen.add(i)
    # Select the original builds first. Extra ordinary-lane runs must not flip
    # their order or crowd the more important staggered moments out of the budget.
    builds = (
        chosen
        if treatment == "build"
        else set(sorted(chosen)[1::2])
        if treatment == "alternate"
        else set()
    )
    remaining = limit - len(cues) - sum(len(cues[i]["words"]) - 1 for i in chosen)
    extra = {}
    for i, offsets in sorted(lane_candidates, key=lambda item: -len(item[1])):
        cue = cues[i]
        cost = len(offsets) - 2
        if i in chosen or cost > remaining:
            continue
        start, end = cue["start_s"], cue["end_s"]
        if any(
            start < cues[j]["end_s"] + lane_gap and end > cues[j]["start_s"] - lane_gap
            for j in chosen
        ):
            continue
        chosen.add(i)
        extra[i] = offsets
        remaining -= cost
    rows, steps = [], []
    for i, cue in enumerate(cues):
        if i not in chosen:
            rows.append(cue)
            continue
        tokens = cue["text"].split()
        offsets = extra.get(i, range(len(tokens) + 1))
        chunks = [tokens[a:b] for a, b in zip(offsets, offsets[1:])]
        pieces = _split_cue(cue, tokens, chunks)
        build = i in builds
        for j, piece in enumerate(pieces):
            if j:
                piece["id"] = f"{cue['id']}-w{j}"
            piece["rhythm_source"] = cue["id"]
            if not build and len(chunks[j]) == 1:
                # The normal lane stays anchored. Only the existing emphasis runs
                # get a larger closing word.
                piece["size_px"] = 72 if i in extra else (92 if j == len(pieces) - 1 else 78)
        if build:
            steps.append([p["id"] for p in pieces])
        rows.extend(pieces)
    if len(rows) > limit or len({c.get("id") for c in rows}) != len(rows):
        return cues, []
    return rows, steps


def split_phrases(cues, mode, limit):
    from app.pipeline.captions import _split_cue

    rows, groups, group = [], [], []
    for cue in cues:
        words = cue.get("words")
        tokens = str(cue.get("text") or "").split()
        if (
            not tokens
            or len(tokens) > limit
            or not all(isinstance(cue.get(k), (float, int)) for k in ("start_s", "end_s"))
            or len(str(cue.get("id"))) > 150
            or not isinstance(words, list)
            or len(words) != len(tokens)
            or not cue.get("id")
            or cue.get("translation")
            or cue.get("hidden_spans")
            or any(
                not isinstance(w, dict)
                or w.get("text") != t
                or not all(isinstance(w.get(k), (float, int)) for k in ("start_s", "end_s"))
                or not cue["start_s"] <= w["start_s"] < w["end_s"] <= cue["end_s"]
                for w, t in zip(words, tokens, strict=True)
            )
            or any(a["start_s"] >= b["start_s"] for a, b in zip(words, words[1:]))
        ):
            rows.append(cue)
            group = []
            continue
        chunks = _chunks(tokens, words, cue["end_s"], "scatter" if mode == "mixed" else mode)
        for piece in _split_cue(cue, tokens, chunks):
            if group and (
                len(group) >= (2 if mode == "headline" else 3)
                or (piece["text"][:1].isdigit() and len(group) >= 2)
                or piece["start_s"] - rows[-1]["words"][-1]["end_s"] > 0.30
                or piece["end_s"] - group[0]["start_s"] > 3.65
                or rows[-1]["text"].endswith((".", "?", "!", "…"))
            ):
                group = []
            if piece["end_s"] - piece["words"][-1]["end_s"] > 0.65:
                piece["end_s"] = round(piece["words"][-1]["end_s"] + 0.27, 3)
            if not group:
                groups.append(group)
            group.append(piece)
            rows.append(piece)
    if (
        (len(rows) > limit and mode != "mixed")
        or not all(c.get("id") for c in rows)
        or len({c.get("id") for c in rows}) != len(rows)
    ):
        return cues, []
    ids = [[c["id"] for c in group] for group in groups]
    if mode == "mixed":
        return _mixed(cues, rows, ids, limit)
    return rows, ids


def targets(mode, index, count):
    """Reading order and type hierarchy. Mirror the composition between thoughts."""
    if mode == "headline":
        points = (
            [(0.5, 0.19, 78), (0.48, 0.299, 150)]
            if index % 2 == 0
            else [(0.46, 0.205, 136), (0.54, 0.775, 76)]
        )
    elif mode == "cascade":
        points = [(0.275, 0.108, 67), (0.47, 0.214, 108), (0.675, 0.316, 82)]
        if index % 3 == 1:
            points = [(0.35, 0.185, 99), (0.46, 0.72, 65), (0.58, 0.803, 91)]
    else:
        points = [
            [(0.26, 0.194, 82), (0.69, 0.292, 126), (0.33, 0.772, 87)],
            [(0.7, 0.19, 111), (0.25, 0.297, 74), (0.63, 0.766, 119)],
            [(0.27, 0.221, 115), (0.7, 0.704, 72), (0.32, 0.797, 96)],
        ][index % 3]
    if count == 1:
        return [
            (points[0][0], 0.21 if index % 2 == 0 else 0.764, 122 if mode == "headline" else 94)
        ]
    return points[:count]


def _compact_block(group, index, *, font, look, canvas, blocked, active):
    """Place every line as one unit. Reserve the entire block from the first word."""
    from app.pipeline import text_overlay_skia as skia

    count = len(group)
    number = next((i for i, c in enumerate(group) if c["text"][:1].isdigit()), None)
    focus = (
        number
        if number is not None
        else (count - 2 if group[0]["text"].endswith(",") and count >= 3 else count - 1)
    )
    sizes, widths = [], []
    for i, cue in enumerate(group):
        width = skia._measure_line(font, cue["text"], 0, shape_text=True)
        target = (148 if i == number else 122) if i == focus else (80 if i > focus else 70)
        size = min(
            target, int(100 * canvas.width * min(0.66, look.max_width_frac or 0.68) / max(width, 1))
        )
        if size < 46:
            return {}
        sizes.append(size)
        widths.append(width * size / (200 * canvas.width) + 0.018)
    # The baselines follow the actual type sizes, keeping setup, figure and unit together.
    offsets = [0.0]
    for a, b in zip(sizes, sizes[1:]):
        offsets.append(offsets[-1] + 0.55 * (a + b) / canvas.height + 0.008)
    centers = _block_centers(count, index)
    for mid in (0.248, 0.214, 0.307, 0.69, 0.77):
        result = {}
        for cue, x, size, w, offset in zip(group, centers, sizes, widths, offsets, strict=True):
            y = mid + offset - offsets[-1] / 2
            x = max(0.056 + w, min(0.92 - w, x))
            h = 0.55 * size / canvas.height + 0.004
            rect = (x - w, y - h, x + w, y + h)
            if (
                rect[1] < 0.09
                or rect[3] > 0.87
                or any(_overlap(rect, b) for b in blocked)
                or band_coverage(active, rect)[1] > 0.5
            ):
                break
            result[cue["id"]] = dict(
                position_x_frac=x, position_y_frac=y, size_px=size, scatter_group=group[0]["id"]
            )
        else:
            return result
    return {}


def _block_centers(count, index):
    # A shallow zigzag keeps the scattered rhythm within one reading area.
    return (
        [0.49 + (0.12 if (i + index) % 2 else -0.12) for i in range(count)] if count > 1 else [0.49]
    )


def _word_line(group, *, font, canvas, blocked, active):
    """Reveal one fixed row left to right, without recentering earlier words."""
    import unicodedata

    from app.pipeline import text_overlay_skia as skia

    if any(unicodedata.bidirectional(c) in {"R", "AL"} for row in group for c in row["text"]):
        return {}
    widths = [skia._measure_line(font, row["text"], 0, shape_text=True) / 100 for row in group]
    width = sum(widths) + 0.34 * (len(group) - 1)
    size = min(84, int(0.74 * canvas.width / max(width, 1)))
    if size < 46:
        return {}
    left = 0.49 - width * size / canvas.width / 2
    h = 0.6 * size / canvas.height + 0.006
    for y in (0.827, 0.232, 0.31, 0.695):
        rect = (left - 0.012, y - h, 0.98 - left + 0.012, y + h)
        if any(_overlap(rect, b) for b in blocked) or band_coverage(active, rect)[1] > 0.5:
            continue
        result = {}
        for cue, w in zip(group, widths, strict=True):
            result[cue["id"]] = dict(
                position_x_frac=left + w * size / canvas.width / 2,
                position_y_frac=y,
                size_px=size,
                scatter_group=group[0]["id"],
            )
            left += (w + 0.34) * size / canvas.width
        return result
    return {}


def positions(mode, groups, cues, frames, obstacles, pictures, *, look, canvas, word_lines=()):
    from app.pipeline import text_overlay_skia as skia
    from app.pipeline.phone_captions import _caption_font

    by_id = {c.get("id"): c for c in cues}
    maps = [(f, edge_maps(f.pixels, f.width, f.height)) for f in frames]
    face = skia._resolve_typeface_for_overlay({"font_family": look.font_family}).typeface
    font = _caption_font(face, 100)
    out = {}
    for index, ids in enumerate(groups):
        if any(k not in by_id for k in ids):
            continue
        group = [by_id[k] for k in ids]
        start, end = group[0]["start_s"], group[-1]["end_s"]
        active = [m for f, m in maps if f.start_s < end and start < f.end_s]
        if (
            not active
            or any(p["start_s"] < end and start < p["end_s"] for p in pictures)
            or any(
                not any(f.start_s < c["end_s"] and c["start_s"] < f.end_s for f in frames)
                for c in group
            )
        ):
            continue
        blocked = [
            b["box"] if isinstance(b, dict) else b
            for b in obstacles
            if not isinstance(b, dict)
            or (b.get("start_s", 0) < end and start < b.get("end_s", end))
        ]
        if ids[0] in word_lines:
            out.update(_word_line(group, font=font, canvas=canvas, blocked=blocked, active=active))
            continue
        if mode == "mixed":
            out.update(
                _compact_block(
                    group,
                    index,
                    font=font,
                    look=look,
                    canvas=canvas,
                    blocked=blocked,
                    active=active,
                )
            )
            continue
        spots = {}
        points = targets(mode, index, len(group))
        # When a close-up fills the lower half, use the clear space above it.
        if any(b[3] > 0.7 for b in blocked):
            if len(group) == 3:
                ys = (
                    (0.181, 0.267, 0.353)
                    if mode == "cascade" or index % 3 == 1
                    else (0.192, 0.307, 0.834)
                )
            elif len(group) == 2:
                separate = index % 2 and not group[0]["text"][:1].isdigit()
                ys = (0.218, 0.834) if separate else (0.19, 0.301)
            else:
                ys = (0.222 if index % 2 == 0 or group[0]["text"][:1].isdigit() else 0.834,)
            points = [
                (x, cy, min(size, 78 if cy > 0.8 else 98 if len(group) == 3 else 150))
                for (x, _, size), cy in zip(points, ys, strict=True)
            ]
        for cue, (x, y, size) in zip(group, points, strict=True):
            text = cue["text"]
            width = skia._measure_line(font, text, 0, shape_text=True)
            if len(text) <= 3 and not text[:1].isdigit():
                size = min(64, size)
            if text[:1].isdigit():
                size = 148
            size = min(
                size,
                int(100 * canvas.width * min(0.66, look.max_width_frac or 0.68) / max(width, 1)),
            )
            if size < 46:
                break
            w, h = width * size / (200 * canvas.width) + 0.018, 0.61 * size / canvas.height + 0.009
            x = max(0.056 + w, min(0.92 - w, x))
            for cy in (y, 0.834, 0.19, 0.30, 0.10, 0.68):
                rect = (x - w, cy - h, x + w, cy + h)
                if rect[3] > 0.877 or rect[1] < 0.065:
                    continue
                if any(_overlap(rect, b) for b in blocked) or any(
                    cy - s["position_y_frac"] < 0.075 for s in spots.values()
                ):
                    continue
                _, strong = band_coverage(active, rect)
                if strong > 0.5:
                    continue
                blocked.append(rect)
                spots[cue["id"]] = dict(
                    position_x_frac=x, position_y_frac=cy, size_px=size, scatter_group=ids[0]
                )
                break
            else:
                break
        if len(spots) == len(group):
            out.update(spots)
    return out


def _row_fits(group, spots, look, canvas):
    from app.pipeline import text_overlay_skia as skia
    from app.pipeline.phone_captions import _caption_font

    if look is None or canvas is None or look.text_anchor not in (None, "center"):
        return False
    right = 0
    for row, spot in zip(group, spots, strict=True):
        if len(row["text"].split()) != 1 or row.get("font_family"):
            return False
        face = skia._resolve_typeface_for_overlay({"font_family": look.font_family}).typeface
        font = _caption_font(face, spot["size_px"])
        ink = skia._measure_line(font, row["text"], 0, shape_text=True)
        half = (
            ink / 2
            + (row.get("stroke_width") if row.get("stroke_width") is not None else look.outline_px)
            + 1
        ) / canvas.width
        x = spot["position_x_frac"]
        if x - half < right or x + half > 1:
            return False
        right = x + half
    return True


def hold_ends(cues, overrides, hidden, *, look=None, canvas=None, ordinary_y=None):
    """Recheck saved groups after edits. Never carry a phrase across a cut or collision."""
    groups = {}
    skipped = {(overrides.get(k) or {}).get("scatter_group") for k in hidden}
    for i, cue in enumerate(cues):
        key = (overrides.get(cue.get("id")) or {}).get("scatter_group")
        if isinstance(key, str) and key not in skipped:
            groups.setdefault(key, []).append(i)
    ends = {}
    for key, indices in groups.items():
        i, j = indices[0], indices[-1]
        group = cues[i : j + 1]
        if (
            not 2 <= len(indices) <= 4
            or len(group) != len(indices)
            or group[0]["id"] != key
            or len({c["id"] for c in group}) != len(group)
            or group[-1]["end_s"] - group[0]["start_s"] > 4
            or any(b["start_s"] - a["end_s"] > 0.45 for a, b in zip(group, group[1:]))
        ):
            continue
        spots = [overrides[c["id"]] for c in group]
        if any(
            any(s.get(k) is None for k in ("position_x_frac", "position_y_frac", "size_px"))
            for s in spots
        ):
            continue
        if len({s["position_y_frac"] for s in spots}) == 1:
            if not _row_fits(group, spots, look, canvas):
                continue
        elif any(
            abs(a["position_y_frac"] - b["position_y_frac"])
            < 0.55 * (a["size_px"] + b["size_px"]) / 1920 + 0.007
            for n, a in enumerate(spots)
            for b in spots[n + 1 :]
        ):
            continue
        elif ordinary_y is not None:
            # Older edits can have a whole stack centred on the ordinary line.
            top = min(s["position_y_frac"] - 0.65 * s["size_px"] / canvas.height for s in spots)
            bottom = max(s["position_y_frac"] + 0.65 * s["size_px"] / canvas.height for s in spots)
            if top <= ordinary_y <= bottom:
                continue
        for k in indices[:-1]:
            ends[k] = group[-1]["end_s"]
    return ends
