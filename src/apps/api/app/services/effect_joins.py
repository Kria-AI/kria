"""Join records, risk flags and stale-result rejection for editable effects (KRI-1821).

A join stores both source IDs, revisions, presentation timestamps, rotation,
pre-effect framing, color conversion and hashes of the selected pixels. Title,
downstream color grade and volume are not dependencies. When pixels change the
store offers a clean cut, keeping the clips as independent footage, or quoting a
replacement. It never purchases or silently replaces a take.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import structlog

from app.services.reference_frames import (
    ExtractedReferenceFrame,
    FramePair,
    Framing,
    extract_frame_pair,
    redact_media_ref,
)

log = structlog.get_logger()

PIXEL_CHANGE_OPTIONS = ("clean_cut", "keep_independent", "quote_replacement")
MIN_HANDLE_S = 0.15
ABRUPT_MOTION_DELTA = 40.0
TITLE_SCORE_THRESHOLD = 0.18
ASPECT_TOLERANCE = 0.08


@dataclass
class SourceRecord:
    source_id: str
    path: Path
    revision: str
    source_start_s: float
    source_end_s: float
    framing: Framing | None = None
    media_url: str | None = None
    order: int = 0


@dataclass
class JoinRecord:
    join_id: str
    start: ExtractedReferenceFrame
    end: ExtractedReferenceFrame
    start_pts_s: float
    end_pts_s: float
    entry: str | None
    start_range: tuple[float, float]
    end_range: tuple[float, float]
    title: str | None = None
    color_grade: str | None = None
    volume: float = 1.0
    stale: bool = False
    options: list[dict[str, str]] = field(default_factory=list)
    risks: list[str] = field(default_factory=list)
    dependency_digest: str = ""
    baseline_digest: str = ""
    target_aspect: float = 9 / 16
    history: list[dict[str, Any]] = field(default_factory=list)
    automatic_purchase: bool = False
    silent_replacement: bool = False


@dataclass(frozen=True)
class GenerationTicket:
    generation_id: str
    join_id: str
    dependency_digest: str
    purchase_count: int = 0


@dataclass(frozen=True)
class GenerationDecision:
    accepted: bool
    stale: bool
    purchase_count: int
    automatic_purchase: bool
    silent_replacement: bool
    replaced: bool
    options: list[dict[str, str]]
    result_token: str | None = None


@dataclass(frozen=True)
class RemovedJoin:
    join_id: str
    start_range: tuple[float, float]
    end_range: tuple[float, float]


def _options() -> list[dict[str, str]]:
    return [{"kind": kind} for kind in PIXEL_CHANGE_OPTIONS]


def _aspect(frame: ExtractedReferenceFrame) -> float:
    if frame.height <= 0:
        return 0.0
    return frame.width / frame.height


def _framing_supported(framing: Framing | None) -> bool:
    if framing is None:
        return True
    if framing.width <= 0 or framing.height <= 0:
        return False
    if framing.x < 0 or framing.y < 0:
        return False
    if framing.x + framing.width > 1.0 + 1e-6:
        return False
    if framing.y + framing.height > 1.0 + 1e-6:
        return False
    return True


def inspect_join_risks(
    *,
    start: ExtractedReferenceFrame,
    end: ExtractedReferenceFrame,
    start_source_end_s: float,
    end_source_start_s: float,
    target_aspect: float,
    start_framing: Framing | None = None,
    end_framing: Framing | None = None,
) -> list[str]:
    risks: list[str] = []
    start_handle = max(0.0, start_source_end_s - start.presentation_pts_s)
    end_handle = max(0.0, end.presentation_pts_s - end_source_start_s)
    if start_handle < MIN_HANDLE_S or end_handle < MIN_HANDLE_S:
        risks.append("short_handle")
    if (start_source_end_s - start.source_start_s) < MIN_HANDLE_S or (
        end.source_end_s - end_source_start_s
    ) < MIN_HANDLE_S:
        risks.append("insufficient_footage")
    if start.motion_delta >= ABRUPT_MOTION_DELTA or end.motion_delta >= ABRUPT_MOTION_DELTA:
        risks.append("abrupt_motion")
    if start.title_score >= TITLE_SCORE_THRESHOLD or end.title_score >= TITLE_SCORE_THRESHOLD:
        risks.append("overlaid_source_title")
    start_crop = start_framing if start_framing is not None else start.framing
    end_crop = end_framing if end_framing is not None else end.framing
    if not _framing_supported(start_crop) or not _framing_supported(end_crop):
        risks.append("unsupported_crop")
    start_aspect = _aspect(start)
    end_aspect = _aspect(end)
    if start_aspect <= 0 or end_aspect <= 0 or target_aspect <= 0:
        risks.append("unsupported_aspect")
    else:
        mixed = abs(start_aspect - end_aspect) / max(start_aspect, end_aspect) > ASPECT_TOLERANCE
        start_off = abs(start_aspect - target_aspect) / target_aspect > ASPECT_TOLERANCE
        end_off = abs(end_aspect - target_aspect) / target_aspect > ASPECT_TOLERANCE
        framed = start_crop is not None and end_crop is not None
        if mixed or ((start_off or end_off) and not framed):
            risks.append("unsupported_aspect")
    # Deduplicate while keeping order.
    seen: set[str] = set()
    ordered: list[str] = []
    for risk in risks:
        if risk not in seen:
            seen.add(risk)
            ordered.append(risk)
    return ordered


def dependency_payload(start: ExtractedReferenceFrame, end: ExtractedReferenceFrame) -> dict:
    def one(frame: ExtractedReferenceFrame) -> dict[str, Any]:
        framing = None
        if frame.framing is not None:
            framing = {
                "x": frame.framing.x,
                "y": frame.framing.y,
                "width": frame.framing.width,
                "height": frame.framing.height,
            }
        return {
            "source_id": frame.source_id,
            "revision": frame.revision,
            "presentation_pts_s": frame.presentation_pts_s,
            "rotation_degrees": frame.rotation_degrees,
            "framing": framing,
            "color_conversion": {
                "source_transfer": frame.color_conversion.source_transfer,
                "applied": frame.color_conversion.applied,
            },
            "pixel_hash": frame.pixel_hash,
        }

    return {"start": one(start), "end": one(end)}


def dependency_digest(start: ExtractedReferenceFrame, end: ExtractedReferenceFrame) -> str:
    blob = json.dumps(dependency_payload(start, end), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode()).hexdigest()


class EffectJoinStore:
    """In-memory join store used by extraction callers and tests.

    Persistence onto a project draft is owned by the later illustrated-opening
    work; this object is the contract those callers keep.
    """

    def __init__(self, *, out_dir: str | Path) -> None:
        self.out_dir = Path(out_dir)
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.sources: dict[str, SourceRecord] = {}
        self.joins: dict[str, JoinRecord] = {}
        self.generations: dict[str, GenerationTicket] = {}
        self.removed: dict[str, dict[str, Any]] = {}
        self._order: list[str] = []
        self.purchase_count = 0

    def add_source(
        self,
        source_id: str,
        *,
        path: str | Path,
        revision: str,
        source_start_s: float,
        source_end_s: float,
        framing: Framing | None = None,
        media_url: str | None = None,
    ) -> SourceRecord:
        record = SourceRecord(
            source_id=source_id,
            path=Path(path),
            revision=revision,
            source_start_s=float(source_start_s),
            source_end_s=float(source_end_s),
            framing=framing,
            media_url=media_url,
            order=len(self._order),
        )
        self.sources[source_id] = record
        if source_id not in self._order:
            self._order.append(source_id)
        log.info(
            "effect_join_source_added",
            source_id=source_id,
            revision=revision,
            media=redact_media_ref(media_url or str(path)),
        )
        return record

    def _extract_pair(self, join: JoinRecord) -> FramePair:
        start_src = self.sources[join.start.source_id]
        end_src = self.sources[join.end.source_id]
        return extract_frame_pair(
            start_path=start_src.path,
            end_path=end_src.path,
            start_source_id=start_src.source_id,
            end_source_id=end_src.source_id,
            start_revision=start_src.revision,
            end_revision=end_src.revision,
            start_pts_s=join.start_pts_s,
            end_pts_s=join.end_pts_s,
            out_dir=self.out_dir / join.join_id,
            entry=join.entry,
            start_framing=start_src.framing,
            end_framing=end_src.framing,
            start_source_start_s=start_src.source_start_s,
            start_source_end_s=start_src.source_end_s,
            end_source_start_s=end_src.source_start_s,
            end_source_end_s=end_src.source_end_s,
        )

    def _source_snapshot(self, source: SourceRecord) -> dict[str, Any]:
        return {
            "path": source.path,
            "revision": source.revision,
            "source_start_s": source.source_start_s,
            "source_end_s": source.source_end_s,
            "framing": source.framing,
        }

    def _snapshot(self, join: JoinRecord) -> dict[str, Any]:
        start_src = self.sources[join.start.source_id]
        end_src = self.sources[join.end.source_id]
        return {
            "start": join.start,
            "end": join.end,
            "start_pts_s": join.start_pts_s,
            "end_pts_s": join.end_pts_s,
            "start_range": join.start_range,
            "end_range": join.end_range,
            "digest": join.dependency_digest,
            "baseline_digest": join.baseline_digest,
            "target_aspect": join.target_aspect,
            "stale": join.stale,
            "options": list(join.options),
            "risks": list(join.risks),
            "sources": {
                start_src.source_id: self._source_snapshot(start_src),
                end_src.source_id: self._source_snapshot(end_src),
            },
        }

    def create_join(
        self,
        join_id: str,
        *,
        start_source_id: str,
        end_source_id: str,
        start_pts_s: float,
        end_pts_s: float,
        entry: str | None = None,
        target_aspect: float = 9 / 16,
    ) -> JoinRecord:
        start_src = self.sources[start_source_id]
        end_src = self.sources[end_source_id]
        pair = extract_frame_pair(
            start_path=start_src.path,
            end_path=end_src.path,
            start_source_id=start_src.source_id,
            end_source_id=end_src.source_id,
            start_revision=start_src.revision,
            end_revision=end_src.revision,
            start_pts_s=start_pts_s,
            end_pts_s=end_pts_s,
            out_dir=self.out_dir / join_id,
            entry=entry,
            start_framing=start_src.framing,
            end_framing=end_src.framing,
            start_source_start_s=start_src.source_start_s,
            start_source_end_s=start_src.source_end_s,
            end_source_start_s=end_src.source_start_s,
            end_source_end_s=end_src.source_end_s,
        )
        risks = inspect_join_risks(
            start=pair.start,
            end=pair.end,
            start_source_end_s=start_src.source_end_s,
            end_source_start_s=end_src.source_start_s,
            target_aspect=target_aspect,
            start_framing=start_src.framing,
            end_framing=end_src.framing,
        )
        join = JoinRecord(
            join_id=join_id,
            start=pair.start,
            end=pair.end,
            start_pts_s=start_pts_s,
            end_pts_s=end_pts_s,
            entry=entry,
            start_range=(start_src.source_start_s, start_src.source_end_s),
            end_range=(end_src.source_start_s, end_src.source_end_s),
            risks=risks,
            dependency_digest=dependency_digest(pair.start, pair.end),
            baseline_digest=dependency_digest(pair.start, pair.end),
            target_aspect=float(target_aspect),
        )
        self.joins[join_id] = join
        log.info(
            "effect_join_created",
            join_id=join_id,
            start_source_id=start_source_id,
            end_source_id=end_source_id,
            start_hash=pair.start.pixel_hash,
            end_hash=pair.end.pixel_hash,
            digest=join.dependency_digest,
            risks=risks,
        )
        return join

    def get_join(self, join_id: str) -> JoinRecord:
        return self.joins[join_id]

    def select_frames(self, join_id: str, *, start_pts_s: float, end_pts_s: float) -> JoinRecord:
        join = self.joins[join_id]
        join.history.append(self._snapshot(join))
        join.start_pts_s = start_pts_s
        join.end_pts_s = end_pts_s
        return self._refresh_join(join, reason="select_frames")

    def reset_frames(self, join_id: str) -> JoinRecord:
        join = self.joins[join_id]
        start_src = self.sources[join.start.source_id]
        end_src = self.sources[join.end.source_id]
        return self.select_frames(
            join_id,
            start_pts_s=start_src.source_end_s,
            end_pts_s=end_src.source_start_s,
        )

    def set_framing(self, source_id: str, framing: Framing | None) -> list[JoinRecord]:
        source = self.sources[source_id]
        affected = self._joins_for_source(source_id)
        for join in affected:
            join.history.append(self._snapshot(join))
        source.framing = framing
        return [self._refresh_join(join, reason="framing") for join in affected]

    def set_title(self, join_id: str, title: str | None) -> JoinRecord:
        join = self.joins[join_id]
        join.title = title
        log.info("effect_join_title_changed", join_id=join_id, digest=join.dependency_digest)
        return join

    def set_color_grade(self, join_id: str, color_grade: str | None) -> JoinRecord:
        join = self.joins[join_id]
        join.color_grade = color_grade
        log.info("effect_join_grade_changed", join_id=join_id, digest=join.dependency_digest)
        return join

    def set_volume(self, join_id: str, volume: float) -> JoinRecord:
        join = self.joins[join_id]
        join.volume = float(volume)
        log.info("effect_join_volume_changed", join_id=join_id, digest=join.dependency_digest)
        return join

    def trim_source(
        self, source_id: str, *, source_start_s: float, source_end_s: float
    ) -> list[JoinRecord]:
        source = self.sources[source_id]
        affected = self._joins_for_source(source_id)
        for join in affected:
            join.history.append(self._snapshot(join))
        source.source_start_s = float(source_start_s)
        source.source_end_s = float(source_end_s)
        source.revision = f"{source.revision}+trim"
        refreshed: list[JoinRecord] = []
        for join in affected:
            out_of_range = self._clamp_join_pts_to_sources(join)
            refreshed.append(
                self._refresh_join(join, reason="trim", frame_out_of_range=out_of_range)
            )
        return refreshed

    def reorder_sources(self, order: list[str]) -> list[JoinRecord]:
        self._order = list(order)
        for index, source_id in enumerate(self._order):
            if source_id in self.sources:
                self.sources[source_id].order = index
        changed: list[JoinRecord] = []
        for join in self.joins.values():
            join.history.append(self._snapshot(join))
            changed.append(self._refresh_join(join, reason="reorder", force_stale=True))
        return changed

    def replace_source(
        self, source_id: str, *, path: str | Path, revision: str
    ) -> list[JoinRecord]:
        source = self.sources[source_id]
        affected = self._joins_for_source(source_id)
        for join in affected:
            join.history.append(self._snapshot(join))
        source.path = Path(path)
        source.revision = revision
        return [self._refresh_join(join, reason="replace") for join in affected]

    def begin_generation(self, join_id: str) -> GenerationTicket:
        join = self.joins[join_id]
        current = self._current_digest(join)
        ticket = GenerationTicket(
            generation_id=str(uuid.uuid4()),
            join_id=join_id,
            dependency_digest=current,
            purchase_count=0,
        )
        self.generations[ticket.generation_id] = ticket
        log.info(
            "effect_join_generation_begun",
            join_id=join_id,
            generation_id=ticket.generation_id,
            digest=current,
            purchase_count=0,
        )
        return ticket

    def accept_generation_result(
        self, generation_id: str, *, result_token: str
    ) -> GenerationDecision:
        ticket = self.generations[generation_id]
        join = self.joins[ticket.join_id]
        current = self._current_digest(join)
        if current != ticket.dependency_digest:
            join.stale = True
            join.options = _options()
            log.info(
                "effect_join_stale_result_rejected",
                join_id=join.join_id,
                generation_id=generation_id,
                expected=ticket.dependency_digest,
                current=current,
                purchase_count=0,
            )
            return GenerationDecision(
                accepted=False,
                stale=True,
                purchase_count=0,
                automatic_purchase=False,
                silent_replacement=False,
                replaced=False,
                options=_options(),
                result_token=result_token,
            )
        log.info(
            "effect_join_result_accepted",
            join_id=join.join_id,
            generation_id=generation_id,
            digest=current,
            purchase_count=0,
        )
        return GenerationDecision(
            accepted=True,
            stale=False,
            purchase_count=0,
            automatic_purchase=False,
            silent_replacement=False,
            replaced=False,
            options=[],
            result_token=result_token,
        )

    def undo(self, join_id: str) -> JoinRecord:
        join = self.joins[join_id]
        if not join.history:
            return join
        snap = join.history.pop()
        join.start = snap["start"]
        join.end = snap["end"]
        join.start_pts_s = snap["start_pts_s"]
        join.end_pts_s = snap["end_pts_s"]
        join.start_range = snap["start_range"]
        join.end_range = snap["end_range"]
        join.dependency_digest = snap["digest"]
        join.baseline_digest = snap.get("baseline_digest", snap["digest"])
        join.target_aspect = float(snap.get("target_aspect", join.target_aspect))
        join.stale = snap["stale"]
        join.options = list(snap["options"])
        join.risks = list(snap.get("risks", join.risks))
        for source_id, state in snap["sources"].items():
            source = self.sources[source_id]
            source.path = Path(state["path"])
            source.revision = state["revision"]
            source.source_start_s = state["source_start_s"]
            source.source_end_s = state["source_end_s"]
            source.framing = state["framing"]
        log.info(
            "effect_join_undo",
            join_id=join_id,
            start_hash=join.start.pixel_hash,
            end_hash=join.end.pixel_hash,
        )
        return join

    def restore(self, join_id: str) -> JoinRecord:
        return self.undo(join_id) if self.joins[join_id].history else self.joins[join_id]

    def remove_join(self, join_id: str) -> RemovedJoin:
        join = self.joins.pop(join_id)
        preserved = {
            "start": {
                "source_id": join.start.source_id,
                "start_s": join.start_range[0],
                "end_s": join.start_range[1],
            },
            "end": {
                "source_id": join.end.source_id,
                "start_s": join.end_range[0],
                "end_s": join.end_range[1],
            },
        }
        self.removed[join_id] = preserved
        log.info("effect_join_removed", join_id=join_id, preserved=preserved)
        return RemovedJoin(join_id=join_id, start_range=join.start_range, end_range=join.end_range)

    def preserved_ranges(self, join_id: str) -> dict[str, Any]:
        return self.removed[join_id]

    def _joins_for_source(self, source_id: str) -> list[JoinRecord]:
        return [
            join
            for join in self.joins.values()
            if join.start.source_id == source_id or join.end.source_id == source_id
        ]

    def _current_digest(self, join: JoinRecord) -> str:
        pair = self._extract_pair(join)
        return dependency_digest(pair.start, pair.end)

    def _clamp_join_pts_to_sources(self, join: JoinRecord) -> bool:
        start_src = self.sources[join.start.source_id]
        end_src = self.sources[join.end.source_id]
        out_of_range = False
        if (
            join.start_pts_s < start_src.source_start_s - 1e-6
            or join.start_pts_s > start_src.source_end_s + 1e-6
        ):
            out_of_range = True
            join.start_pts_s = min(
                max(join.start_pts_s, start_src.source_start_s), start_src.source_end_s
            )
        if (
            join.end_pts_s < end_src.source_start_s - 1e-6
            or join.end_pts_s > end_src.source_end_s + 1e-6
        ):
            out_of_range = True
            join.end_pts_s = min(max(join.end_pts_s, end_src.source_start_s), end_src.source_end_s)
        return out_of_range

    def _refresh_join(
        self,
        join: JoinRecord,
        *,
        reason: str,
        force_stale: bool = False,
        frame_out_of_range: bool = False,
    ) -> JoinRecord:
        pair = self._extract_pair(join)
        start_src = self.sources[pair.start.source_id]
        end_src = self.sources[pair.end.source_id]
        join.start = pair.start
        join.end = pair.end
        join.start_range = (start_src.source_start_s, start_src.source_end_s)
        join.end_range = (end_src.source_start_s, end_src.source_end_s)
        join.dependency_digest = dependency_digest(pair.start, pair.end)
        join.risks = inspect_join_risks(
            start=pair.start,
            end=pair.end,
            start_source_end_s=start_src.source_end_s,
            end_source_start_s=end_src.source_start_s,
            target_aspect=join.target_aspect,
            start_framing=start_src.framing,
            end_framing=end_src.framing,
        )
        if frame_out_of_range and "frame_out_of_range" not in join.risks:
            join.risks.append("frame_out_of_range")
        digest_changed = join.dependency_digest != join.baseline_digest
        join.stale = force_stale or digest_changed or frame_out_of_range
        join.options = _options() if join.stale else []
        log.info(
            "effect_join_rechecked",
            join_id=join.join_id,
            reason=reason,
            stale=join.stale,
            start_hash=pair.start.pixel_hash,
            end_hash=pair.end.pixel_hash,
            purchase_count=0,
        )
        return join
