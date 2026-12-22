"""Fail-closed verification of cloud render outputs against pinned requirements."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, ValidationError

from app.pipeline.cloud_render_evidence import (
    CLOUD_EVIDENCE_KEY,
    TEXT_WINDOW_TOLERANCE_S,
    CloudPictureSegment,
    CloudTextEvidence,
    collapse_adjacent,
    duration_tolerance_s,
    normalize_text,
    order_satisfied,
)
from app.pipeline.sequence_text_evidence import text_matches
from app.services.contract_check_rollout import ENFORCE, LOG_ONLY
from app.services.creator_render_contract import (
    CONTRACT_FIELD,
    CONTRACT_REQUIREMENTS,
    REQUIREMENT_FIELD_PATHS,
    REQUIREMENT_VERSION_FIELD,
    AdapterDeclaration,
    CreatorRenderContract,
    CreatorRenderContractError,
    Decline,
    DeclineReason,
    _creative_declined,
    _creative_mode,
    chapter_text_matches,
    plan_voiceover_path,
    read_render_contract,
    source_group_text_matches,
    stamped_plan_contract,
    text_field_path,
    text_source_group,
    unresolved_field_path,
)


class CloudRenderContractError(ValueError):
    """A playable cloud artifact lacks proof for a confirmed requirement.

    ``decline_reason`` / ``field_path`` / ``alternative`` are the typed decline
    that survives into the job failure payload and the creator recovery.
    """

    def __init__(
        self,
        message: str,
        *,
        decline_reason: DeclineReason | None = None,
        field_path: str | None = None,
        alternative: str | None = None,
    ) -> None:
        super().__init__(message)
        self.decline_reason = decline_reason
        self.field_path = field_path
        self.alternative = alternative


_ASK_PHONE = (
    "Ask for it to be rendered on your iPhone, where I can check it, "
    "or tell me to drop that requirement."
)
_RETRY = "I can render it again, or you can relax the requirement."
_ASK_SPEECH_MONTAGE = (
    "Ask for a spoken-excerpt montage on your iPhone, which can keep only that camera audio, "
    "or tell me to drop that requirement."
)

# What each cloud requirement declines with when an adapter does not prove it.
# Preflight refuses these before any ingest/model/render spend; publication
# refuses them again.  An adapter lifts one only by listing it as consumed AND
# emitting the receipt evidence for it (see CLOUD_ADAPTER_DECLARATIONS).
CLOUD_UNEVIDENCED: dict[str, Decline] = {
    "exact_texts": Decline("capability_unavailable", _ASK_PHONE),
    "audio_source_ids": Decline("capability_unavailable", _ASK_PHONE),
    "original_audio": Decline("capability_unavailable", _ASK_PHONE),
    "order_required": Decline("capability_unavailable", _ASK_PHONE),
    # Leverkusen M2: no cloud renderer keeps a hidden part out or reports the source windows
    # it read, so a part the creator hid is refused before any render, on every cloud route.
    "hidden_parts": Decline("capability_unavailable", _ASK_PHONE),
}
_CLOUD_UNRESOLVED = Decline("needs_choice", "Tell me which option you want and I'll continue.")
# A requirement a cloud adapter can in principle prove, but whose renderer did
# not emit the receipt/measurement on this output.
_CLOUD_NO_RECEIPT = Decline("evidence_missing", _RETRY)
# A requirement that can never be proven by this adapter at all.
_CLOUD_NEVER = Decline("capability_unavailable", _ASK_PHONE)


def _cloud(
    adapter: str,
    consumes: set[str],
    *,
    never: frozenset[str] = frozenset(),
    **overrides: Decline,
) -> AdapterDeclaration:
    """Declare a cloud adapter: everything not consumed is declined, typed.

    ``never`` lists requirements the adapter can structurally never prove
    (a still-image post has no length or voice); the rest decline as the
    shared defaults unless ``overrides`` supplies an adapter-specific
    alternative.
    """

    declines: dict[str, Decline] = {}
    for requirement in CONTRACT_REQUIREMENTS:
        if requirement in consumes or requirement == "unresolved":
            continue
        if requirement in overrides:
            declines[requirement] = overrides[requirement]
        elif requirement in never:
            declines[requirement] = _CLOUD_NEVER
        else:
            declines[requirement] = CLOUD_UNEVIDENCED.get(requirement, _CLOUD_NO_RECEIPT)
    declines["unresolved"] = _CLOUD_UNRESOLVED
    return AdapterDeclaration(adapter, frozenset(consumes), declines)


_ASK_CHRONOLOGICAL = (
    "Ask for it to be rendered on your iPhone, which renders clips in the order you confirmed, "
    "or tell me to drop that requirement."
)
_ASK_CAMERA_AUDIO = (
    "Ask for a spoken-excerpt montage on your iPhone, which keeps or mutes camera audio as you "
    "confirmed, or tell me to drop that requirement."
)

# What the cloud adapters HONOUR (``consumes``, and so lift at preflight) is not what
# their receipts can REPORT.  A requirement is lifted only where the renderer follows
# it by construction (or a cheap pre-render gate proves the plan already does), so a
# default contracted job never renders everything and then fails publication.  The
# post-render verifier stays the last line of defence, never the first.
#
#   guided  honours: typed exact text (opening, closing, shot labels flow into the
#                    snapshot), camera audio (``montage_audio`` is in the snapshot),
#                    recorded voice (execution contract + pinned narration mix).  Text
#                    and camera audio are also GATED on the pinned plan, and order is
#                    GATED because the builder only covers a media set:
#                    ``check_guided_plan`` runs before any render.
#   classic honours: the recorded voice only (by archetype).  Its matcher is greedy and
#                    never reads the contract's order, and its song variants replace
#                    camera audio while track-less ones keep it.
CLOUD_ADAPTER_DECLARATIONS: dict[str, AdapterDeclaration] = {
    declaration.adapter: declaration
    for declaration in (
        _cloud(
            "cloud_guided_story",
            {"duration_s", "require_voiceover", "original_audio", "exact_texts", "order_required"},
            # It mixes every clip's own sound, so it cannot restrict to a *named* set.
            audio_source_ids=Decline("capability_unavailable", _ASK_SPEECH_MONTAGE),
        ),
        _cloud(
            "cloud_classic",
            {"duration_s", "require_voiceover"},
            audio_source_ids=Decline("capability_unavailable", _ASK_SPEECH_MONTAGE),
            order_required=Decline("capability_unavailable", _ASK_CHRONOLOGICAL),
            original_audio=Decline("capability_unavailable", _ASK_CAMERA_AUDIO),
        ),
        # Slide posts are stills: no length, no voice, no camera audio, no order.
        _cloud(
            "cloud_slides",
            set(),
            never=frozenset({"duration_s", "require_voiceover"}),
        ),
    )
}

# What each adapter's receipts can REPORT (a superset of what it honours): the
# evidence is emitted for the verifier, the corpus and the editor, but only honoured
# requirements are lifted.
CLOUD_EVIDENCES: dict[str, frozenset[str]] = {
    "cloud_guided_story": frozenset(
        {"duration_s", "require_voiceover", "original_audio", "exact_texts", "order_required"}
    ),
    "cloud_classic": frozenset(
        {"duration_s", "require_voiceover", "original_audio", "order_required"}
    ),
    "cloud_slides": frozenset(),
}

# Classic archetypes whose renderers emit ``classic_render_receipt`` evidence.
CLASSIC_EVIDENCE_ARCHETYPES = frozenset(
    {"montage", "day_vlog", "single_hero", "voiceover", "narrated"}
)
# The only classic archetypes that structurally emit no receipt. An unset
# archetype is montage, which can emit one, so it is not in this set.
_RECEIPTLESS_CLASSIC_ARCHETYPES = frozenset({"talking_head", "subtitled"})
# The honoured classic requirements only a receipt can prove.
_CLASSIC_RECEIPT_REQUIREMENTS = ("require_voiceover",)

_MESSAGE_PREFLIGHT = {
    "exact_texts": "This cloud renderer can't verify confirmed on-screen text yet.",
    "audio_source_ids": "This cloud renderer can't verify confirmed camera-audio sources yet.",
    "original_audio": (
        "This cloud renderer can't verify confirmed camera-audio muting or preservation yet."
    ),
    "order_required": "This cloud renderer can't verify the confirmed clip order yet.",
    "duration_s": "This cloud renderer can't produce a verified length for this edit.",
    "require_voiceover": "This cloud renderer can't carry your recorded voice for this edit.",
    "hidden_parts": "This cloud renderer can't keep out the part of a clip you asked me to hide.",
}


def cloud_adapter_for_variant(variant: Mapping[str, Any]) -> str:
    """The cloud adapter that rendered ``variant`` (classic unless it says otherwise)."""

    archetype = variant.get("resolved_archetype")
    if archetype == "guided_story":
        return "cloud_guided_story"
    if archetype == "slides":
        return "cloud_slides"
    return "cloud_classic"


def cloud_adapter_for_job(assembly: Mapping[str, Any], candidates: Mapping[str, Any]) -> str | None:
    """The adapter the worker will dispatch this job to, or ``None`` if undecidable.

    Mirrors the dispatch in ``_run_generative_job_impl``: a guided snapshot that
    applies to the declared intent wins, then slide posts, then the classic
    renderers.  ``None`` (an inconsistent guided binding the dispatcher itself
    rejects) makes preflight fall back to the conservative no-adapter rule.
    """

    from app.agents._schemas.edit_format import guided_edit_applicable  # noqa: PLC0415
    from app.services.creator_execution_contract import validate_execution_binding  # noqa: PLC0415

    render_intent = candidates.get("declared_edit_format", candidates.get("edit_format"))
    try:
        # KRI-470 PR-F: a plan-authority job's voice is the approved contract's, exactly as
        # the dispatcher reads it (a stray attached recording does not pick the adapter).
        voiceover = plan_voiceover_path(
            stamped_plan_contract(assembly, candidates),
            candidates.get("voiceover_gcs_path") or None,
        )
    except CreatorRenderContractError:
        return None  # the preflight reports the unreadable contract with its own typed decline
    snapshot = assembly.get("guided_edit")
    try:
        applicable = guided_edit_applicable(render_intent, has_voiceover=bool(voiceover))
        if validate_execution_binding(snapshot, candidates.get("creator_strategy"), voiceover):
            applicable = True
    except ValueError:
        return None
    if snapshot is not None and applicable:
        return "cloud_guided_story"
    if render_intent == "slides":
        return "cloud_slides"
    return "cloud_classic"


def _decline(
    requirement: str,
    message: str,
    *,
    field_path: str | None = None,
    declaration: AdapterDeclaration | None = None,
    evidence: bool = False,
) -> CloudRenderContractError:
    """The typed refusal for ``requirement``.

    ``evidence`` marks a requirement the adapter does consume but whose receipt
    evidence is absent or contradicts the contract (``evidence_missing``).
    Otherwise the reason is the adapter's declared decline for it.
    """

    if requirement == "unresolved":
        decline = _CLOUD_UNRESOLVED
        # KRI-794: an unresolved order line names the order choice, as on the phone.
        field_path = field_path or unresolved_field_path(message)
    elif evidence:
        decline = _CLOUD_NO_RECEIPT
    elif declaration is not None and requirement in declaration.declines:
        decline = declaration.declines[requirement]
    else:
        decline = CLOUD_UNEVIDENCED.get(requirement) or _CLOUD_NO_RECEIPT
    return CloudRenderContractError(
        message,
        decline_reason=decline.reason,
        field_path=field_path or REQUIREMENT_FIELD_PATHS.get(requirement),
        alternative=decline.alternative or None,
    )


def _text_path(contract: CreatorRenderContract) -> str | None:
    return text_field_path(contract.exact_texts[0]) if contract.exact_texts else None


def _measured_duration(actual: object) -> bool:
    return not isinstance(actual, bool) and isinstance(actual, int | float) and actual > 0


def _text_deviation_name(message: str) -> str | None:
    """The creative note for a known text miss. ``None`` when the proof itself is missing."""
    if "long enough" in message:
        return "exact_texts_short"
    if "wrong place" in message:
        return "exact_texts_placement"
    if "missing confirmed" in message:
        return "exact_texts_missing"
    return None


def _cloud_creative(
    receipts: list[dict[str, Any]],
    contract: CreatorRenderContract,
    *,
    name: str,
    mode: str,
    requirement: str,
    message: str,
    field_path: str | None = None,
    declaration: AdapterDeclaration | None = None,
    evidence: bool = False,
    expected: Any = None,
    actual: Any = None,
) -> None:
    """Record one creative cloud miss, or re-raise it when the mode is enforce."""

    def verifier() -> None:
        raise _decline(
            requirement,
            message,
            field_path=field_path,
            declaration=declaration,
            evidence=evidence,
        )

    _creative_declined(
        receipts,
        name=name,
        mode=mode,
        generation_id=contract.generation_id,
        verifier=verifier,
        expected=expected,
        actual=actual,
        decline_type=CloudRenderContractError,
    )


def _pinned_contract(
    assembly: Mapping[str, Any], candidates: Mapping[str, Any] | None
) -> CreatorRenderContract | None:
    if candidates and candidates.get(REQUIREMENT_VERSION_FIELD) == 1:
        if not isinstance(assembly.get(CONTRACT_FIELD), Mapping):
            raise CloudRenderContractError(
                "This edit's confirmed requirements are missing.",
                decline_reason="evidence_missing",
                field_path=CONTRACT_FIELD,
            )
    try:
        return read_render_contract(assembly)
    except CreatorRenderContractError as exc:
        raise CloudRenderContractError(str(exc)) from exc


def preflight_cloud_contract(
    assembly: Mapping[str, Any],
    *,
    candidates: Mapping[str, Any] | None = None,
    adapter: str | None = None,
    creative_check_mode: str = ENFORCE,
) -> list[dict[str, Any]]:
    """Decline requirements the dispatched cloud adapter cannot evidence, before work.

    With ``adapter`` the job's own adapter declaration decides: a requirement it
    consumes passes (publication verifies it against the render's receipt) and
    everything else declines with its declared reason.  Without an adapter the
    rule stays the conservative pre-PR one -- a requirement passes only if every
    cloud adapter proves it, so nothing is lifted on an unknown route.

    ``creative_check_mode`` defaults to ``enforce``. Production passes the job
    stamp. ``log_only`` records a creative miss (open choice, text, named audio
    set, camera-audio preference, order, length, recorded voice) and returns
    those receipts. A hidden part still raises in both modes: a cloud render
    never proves it stayed out.
    """

    contract = _pinned_contract(assembly, candidates)
    if contract is None:
        return []
    receipts: list[dict[str, Any]] = []
    if contract.hidden_parts:
        # Privacy: a cloud render never proves a hidden part stayed out.
        raise _decline("hidden_parts", _MESSAGE_PREFLIGHT["hidden_parts"])
    if contract.unresolved:
        _cloud_creative(
            receipts,
            contract,
            name="unresolved",
            mode=creative_check_mode,
            requirement="unresolved",
            message=contract.unresolved[0],
            expected=[],
            actual=len(contract.unresolved),
        )
    declaration = CLOUD_ADAPTER_DECLARATIONS[adapter] if adapter else None

    def declined(requirement: str) -> bool:
        if declaration is not None:
            return requirement in declaration.declines
        # Unknown adapter: only requirements the receipt-less default always refused.
        return requirement in CLOUD_UNEVIDENCED

    # Hidden parts are privacy: never a note. The rest are creative commitments
    # this adapter cannot prove; log_only records them and lets the render proceed.
    creative_names = {
        "exact_texts": "exact_texts_unverified",
        "audio_source_ids": "audio_source_ids",
        "original_audio": "original_audio_unverified",
        "order_required": "order_unverified",
        "duration_s": "duration_unverified",
        "require_voiceover": "require_voiceover",
    }
    checks = (
        ("exact_texts", bool(contract.exact_texts), _text_path(contract)),
        ("audio_source_ids", bool(contract.audio_source_ids), None),
        ("original_audio", contract.original_audio is not None, None),
        ("order_required", contract.order_required, None),
        # Length and voice are verified at publication; preflight only refuses
        # them for an adapter that structurally can never prove them.
        ("duration_s", contract.duration_s is not None and declaration is not None, None),
        ("require_voiceover", contract.require_voiceover and declaration is not None, None),
    )
    for requirement, present, field_path in checks:
        if not (present and declined(requirement)):
            continue
        _cloud_creative(
            receipts,
            contract,
            name=creative_names[requirement],
            mode=creative_check_mode,
            requirement=requirement,
            message=_MESSAGE_PREFLIGHT[requirement],
            field_path=field_path,
            declaration=declaration,
        )
    return receipts


def check_classic_archetype(
    assembly: Mapping[str, Any],
    *,
    candidates: Mapping[str, Any] | None,
    archetype: str,
    creative_check_mode: str = ENFORCE,
    receipts: list[dict[str, Any]] | None = None,
) -> None:
    """Decline a classic archetype that emits no receipt for a receipt-only requirement.

    The classic adapter honours the recorded voice, but only the
    montage/voiceover/narrated renderers emit the receipt that proves it.  The
    archetype is known once the footage is analysed; this runs before any variant
    renders so a talking-head or subtitled edit is refused up front instead of
    rendering and then failing publication for lack of evidence.

    ``log_only`` records that the recorded voice could not be proved and lets the
    render continue. The note does not claim the voice is absent. Enforce still
    raises.
    """

    contract = _pinned_contract(assembly, candidates)
    if contract is None or archetype in CLASSIC_EVIDENCE_ARCHETYPES:
        return
    present = {
        "require_voiceover": contract.require_voiceover,
        "original_audio": contract.original_audio is not None,
        "order_required": contract.order_required,
    }
    noted = receipts if receipts is not None else []
    for requirement in _CLASSIC_RECEIPT_REQUIREMENTS:
        if not present[requirement]:
            continue
        message = (
            f"A {archetype.replace('_', ' ')} edit can't prove this confirmed requirement "
            "in the cloud yet."
        )
        refusal = CloudRenderContractError(
            message,
            decline_reason="capability_unavailable",
            field_path=REQUIREMENT_FIELD_PATHS.get(requirement),
            alternative=_ASK_PHONE,
        )
        if requirement != "require_voiceover" or _creative_mode(creative_check_mode) != LOG_ONLY:
            raise refusal

        def _unproved_voice() -> None:
            raise refusal

        _creative_declined(
            noted,
            name="require_voiceover_unverified",
            mode=LOG_ONLY,
            generation_id=contract.generation_id,
            verifier=_unproved_voice,
            expected=True,
            actual=False,
            decline_type=CloudRenderContractError,
        )


def _note_or_raise(
    receipts: list[dict[str, Any]],
    contract: CreatorRenderContract,
    error: CloudRenderContractError,
    *,
    name: str,
    mode: str,
    expected: Any = None,
    actual: Any = None,
) -> None:
    """Re-raise ``error`` in enforce. In log_only, record it and continue."""
    if _creative_mode(mode) != LOG_ONLY:
        raise error

    def verifier() -> None:
        raise error

    _creative_declined(
        receipts,
        name=name,
        mode=LOG_ONLY,
        generation_id=contract.generation_id,
        verifier=verifier,
        expected=expected,
        actual=actual,
        decline_type=CloudRenderContractError,
    )


def check_guided_plan_order(
    assembly: Mapping[str, Any],
    *,
    candidates: Mapping[str, Any] | None,
    plan: Mapping[str, Any],
    creative_check_mode: str = ENFORCE,
    receipts: list[dict[str, Any]] | None = None,
) -> None:
    """Decline, before any render spend, a guided plan that cannot satisfy a confirmed order.

    The guided builder covers a media set but does not order it by the contract, so
    this compares the collapsed media order of the pinned plan's own timeline with
    ``contract.order_ids`` (restricted to the media the plan uses).  Equal passes;
    anything else is a typed ``capability_unavailable`` with a supported alternative
    -- the route resolver (PR-D/F) is what will eventually route it.
    """

    contract = _pinned_contract(assembly, candidates)
    if contract is None or not contract.order_required:
        return
    planned = collapse_adjacent(str(row["media_id"]) for row in plan.get("story_timeline") or [])
    if order_satisfied(contract.order_ids, planned):
        return
    _note_or_raise(
        receipts if receipts is not None else [],
        contract,
        CloudRenderContractError(
            "This guided edit's plan doesn't follow the clip order you confirmed.",
            decline_reason="capability_unavailable",
            field_path=REQUIREMENT_FIELD_PATHS.get("order_required"),
            alternative=_ASK_CHRONOLOGICAL,
        ),
        name="order_required",
        mode=creative_check_mode,
        expected=list(contract.order_ids),
        actual=planned,
    )


def check_guided_plan_audio(
    assembly: Mapping[str, Any],
    *,
    candidates: Mapping[str, Any] | None,
    plan: Mapping[str, Any],
    creative_check_mode: str = ENFORCE,
    receipts: list[dict[str, Any]] | None = None,
) -> None:
    """Decline, before render spend, a plan whose audio contradicts a confirmed camera-audio choice.

    A recorded narration, a song or a muted plan replaces the footage audio, so a
    required camera audio cannot survive; a plan that keeps it cannot satisfy a
    forbidden one.  Footage with no audio stream stays a post-render case.
    """

    contract = _pinned_contract(assembly, candidates)
    if contract is None or contract.original_audio is None:
        return
    from app.pipeline.guided_story import guided_plan_keeps_camera_audio  # noqa: PLC0415

    keeps = guided_plan_keeps_camera_audio(plan)
    if (contract.original_audio == "require") == keeps:
        return
    field_path = REQUIREMENT_FIELD_PATHS.get("original_audio")
    noted = receipts if receipts is not None else []
    if contract.original_audio == "require":
        if contract.require_voiceover and plan.get("narration") is not None:
            _note_or_raise(
                noted,
                contract,
                CloudRenderContractError(
                    "Your recorded voice replaces the camera audio in this edit.",
                    decline_reason="requirement_conflict",
                    field_path=field_path,
                    alternative=(
                        "Choose either your recorded voice or the camera audio for this edit."
                    ),
                ),
                name="original_audio_require",
                mode=creative_check_mode,
                expected="require",
                actual="voiceover",
            )
            return
        message = "This guided edit's plan won't keep the camera audio you confirmed."
        check_name = "original_audio_require"
    else:
        message = "This guided edit's plan would keep camera audio you turned off."
        check_name = "original_audio_forbid"
    _note_or_raise(
        noted,
        contract,
        CloudRenderContractError(
            message,
            decline_reason="capability_unavailable",
            field_path=field_path,
            alternative=_ASK_CAMERA_AUDIO,
        ),
        name=check_name,
        mode=creative_check_mode,
        expected=contract.original_audio,
        actual="kept" if keeps else "replaced",
    )


def check_guided_plan_text(
    assembly: Mapping[str, Any],
    *,
    candidates: Mapping[str, Any] | None,
    plan: Mapping[str, Any],
    creative_check_mode: str = ENFORCE,
    receipts: list[dict[str, Any]] | None = None,
) -> None:
    """Decline, before render spend, confirmed text the pinned plan cannot show.

    Typed copy (opening, closing, shot labels) flows into the snapshot, but brief-derived
    text may have no field there.  The plan's own text layers are checked with the same
    role/window rules as the post-render verifier, assuming every layer renders.
    """

    contract = _pinned_contract(assembly, candidates)
    if contract is None or not contract.exact_texts:
        return
    from app.pipeline.guided_story import guided_plan_text_evidence  # noqa: PLC0415

    try:
        _verify_text(contract, guided_plan_text_evidence(plan), plan.get("resolved_duration_s"))
    except CloudRenderContractError as exc:
        wrapped = CloudRenderContractError(
            "This guided edit's plan doesn't carry the on-screen text you confirmed.",
            decline_reason="capability_unavailable",
            field_path=exc.field_path,
            alternative=(
                "Put that text in the title, closing title or a shot label, or tell me to drop it."
            ),
        )
        name = _text_deviation_name(str(exc)) or "exact_texts_missing"
        if _creative_mode(creative_check_mode) != LOG_ONLY:
            raise wrapped from exc
        _note_or_raise(
            receipts if receipts is not None else [],
            contract,
            wrapped,
            name=name,
            mode=LOG_ONLY,
        )


def check_guided_plan(
    assembly: Mapping[str, Any],
    *,
    candidates: Mapping[str, Any] | None,
    plan: Mapping[str, Any],
    creative_check_mode: str = ENFORCE,
    receipts: list[dict[str, Any]] | None = None,
) -> None:
    """Every cheap pre-render check of a guided plan against the pinned contract."""

    check_guided_plan_order(
        assembly,
        candidates=candidates,
        plan=plan,
        creative_check_mode=creative_check_mode,
        receipts=receipts,
    )
    check_guided_plan_audio(
        assembly,
        candidates=candidates,
        plan=plan,
        creative_check_mode=creative_check_mode,
        receipts=receipts,
    )
    check_guided_plan_text(
        assembly,
        candidates=candidates,
        plan=plan,
        creative_check_mode=creative_check_mode,
        receipts=receipts,
    )


def _numbers_match(actual: object, required: float) -> bool:
    if isinstance(actual, bool) or not isinstance(actual, int | float) or actual <= 0:
        return False
    return abs(float(actual) - required) / required <= 0.1


def _strings(receipt: Mapping[str, Any], key: str) -> tuple[str, ...] | None:
    raw = receipt.get(key)
    if not isinstance(raw, list) or any(not isinstance(value, str) for value in raw):
        return None
    return tuple(raw)


def _rows(receipt: Mapping[str, Any], key: str, model: type[BaseModel]) -> list[Any] | None:
    """Receipt rows parsed through their evidence model, or ``None`` if absent/invalid."""

    raw = receipt.get(key)
    if not isinstance(raw, list):
        return None
    try:
        return [model.model_validate(row) for row in raw]
    except ValidationError:
        return None


# A long edit earns the duration check more drift; the closing title still must sit near the end.
_CLOSING_SLACK_CAP_S = 0.5


def _verify_text(
    contract: CreatorRenderContract, receipt: Mapping[str, Any], duration_s: object
) -> None:
    """Each required text must be a burned layer of the right role, in a plausible window."""

    texts = _rows(receipt, "text_evidence", CloudTextEvidence)
    timeline = _rows(receipt, "picture_timeline", CloudPictureSegment)
    tolerance = TEXT_WINDOW_TOLERANCE_S
    for requirement in contract.exact_texts:
        path = text_field_path(requirement)

        def refuse(message: str, path: str = path) -> CloudRenderContractError:
            return _decline("exact_texts", message, field_path=path, evidence=True)

        if texts is None:
            raise refuse("This edit couldn't verify confirmed on-screen text.")
        wanted = normalize_text(requirement.text)
        matches = text_matches(
            [row.model_dump(mode="json") for row in texts],
            wanted,
            role=requirement.role,
            tolerance_s=tolerance,
            allow_missing_role=False,
        )
        if not matches:
            raise refuse("This edit is missing confirmed on-screen text.")
        if requirement.duration_s is not None:
            matches = [
                row
                for row in matches
                if row["end_s"] - row["start_s"] + tolerance >= requirement.duration_s
            ]
            if not matches:
                raise _decline(
                    "exact_texts",
                    "This edit couldn't keep confirmed text on screen long enough.",
                    field_path=(
                        "opening_title_duration_s"
                        if requirement.role == "opening"
                        else text_field_path(requirement)
                    ),
                    evidence=True,
                )
        if requirement.role == "opening":
            matches = [row for row in matches if row["start_s"] <= tolerance]
        elif requirement.role == "closing":
            if not isinstance(duration_s, int | float) or isinstance(duration_s, bool):
                raise refuse("This edit couldn't measure where its closing text sits.")
            # The planned end sits against a MEASURED duration, which the renderer itself
            # accepts within ``duration_tolerance_s``: use the same slack.
            slack = min(
                _CLOSING_SLACK_CAP_S, max(tolerance, duration_tolerance_s(len(timeline or [])))
            )
            matches = [row for row in matches if row["end_s"] >= float(duration_s) - slack]
        elif requirement.role == "clip":
            if timeline is None:
                raise refuse("This edit couldn't verify which shot carries confirmed text.")
            targets = timeline
            if requirement.shot_index is not None:
                targets = timeline[requirement.shot_index : requirement.shot_index + 1]
            elif requirement.media_id:
                targets = [seg for seg in timeline if seg.media_id == requirement.media_id]
            group = text_source_group(contract.exact_texts, requirement)
            if requirement.chapter_media_ids:
                matches = chapter_text_matches(
                    matches,
                    members=frozenset(requirement.chapter_media_ids),
                    spans=[(seg.media_id, seg.start_s, seg.end_s) for seg in timeline],
                    tolerance_s=tolerance,
                )
            elif group:
                matches = source_group_text_matches(
                    matches,
                    group=group,
                    media_id=requirement.media_id or "",
                    spans=[(seg.media_id, seg.start_s, seg.end_s) for seg in timeline],
                    tolerance_s=tolerance,
                    minimum_overlap_s=1e-6,
                )
            elif not targets or any(
                not any(
                    row["start_s"] >= seg.start_s - tolerance
                    and row["end_s"] <= seg.end_s + tolerance
                    and (row.get("media_id") is None or row.get("media_id") == seg.media_id)
                    for row in matches
                )
                for seg in targets
            ):
                matches = []
        if not matches:
            raise refuse("This edit put confirmed text in the wrong place.")


def verify_cloud_variant(
    assembly: Mapping[str, Any],
    variant: Mapping[str, Any],
    *,
    candidates: Mapping[str, Any] | None = None,
    adapter: str | None = None,
    creative_check_mode: str = ENFORCE,
    receipts: list[dict[str, Any]] | None = None,
) -> CreatorRenderContract | None:
    """Verify a newly playable variant using renderer-produced receipt evidence.

    The variant's adapter declaration decides what is provable: a requirement the
    adapter declines is refused with its declared reason, one it consumes is
    checked against the evidence its renderer emitted, and a missing or
    contradicting receipt field is ``evidence_missing``.  Desired metadata (intro
    text, timelines, or request fields) is intentionally never used as proof.

    ``creative_check_mode`` defaults to ``enforce``. Production passes the job
    stamp. ``log_only`` records a known creative miss and still returns the
    contract. Hidden parts, a missing camera-audio probe (``source_audio_ids``
    absent), an unmeasured length, and a missing order or text proof on an
    adapter that was supposed to emit one still raise in both modes.
    """

    contract = _pinned_contract(assembly, candidates)
    if contract is None:
        return None
    from app.services.length_policy_state import read_length_policy  # noqa: PLC0415

    length_policy = read_length_policy(assembly, contract)
    noted = receipts if receipts is not None else []
    if contract.hidden_parts:
        # Leverkusen M2: a cloud render never proves a hidden part stayed out.
        raise _decline("hidden_parts", _MESSAGE_PREFLIGHT["hidden_parts"])
    if contract.unresolved:
        _cloud_creative(
            noted,
            contract,
            name="unresolved",
            mode=creative_check_mode,
            requirement="unresolved",
            message=contract.unresolved[0],
            expected=[],
            actual=len(contract.unresolved),
        )
    if not any(
        (
            contract.duration_s is not None,
            contract.require_voiceover,
            contract.original_audio is not None,
            bool(contract.audio_source_ids),
            bool(contract.exact_texts),
            contract.order_required,
        )
    ):
        return contract
    declaration = CLOUD_ADAPTER_DECLARATIONS[adapter or cloud_adapter_for_variant(variant)]
    # A requirement the adapter never proves is refused with its declared reason
    # before any receipt is read: a loose list of strings must not pass for
    # opening/closing/per-clip text (an end-card at the opening would be a false
    # positive), and a copied ``source_audio_preserved`` is not camera-audio proof.
    # Log-only records that creative gap and skips the proof it cannot produce.
    # Camera-audio preference still falls through: a missing source-id list blocks.
    skipped: set[str] = set()
    if contract.exact_texts and "exact_texts" in declaration.declines:
        _cloud_creative(
            noted,
            contract,
            name="exact_texts_unverified",
            mode=creative_check_mode,
            requirement="exact_texts",
            message="This edit couldn't verify confirmed on-screen text.",
            field_path=_text_path(contract),
            declaration=declaration,
        )
        skipped.add("exact_texts")
    if contract.audio_source_ids and "audio_source_ids" in declaration.declines:
        _cloud_creative(
            noted,
            contract,
            name="audio_source_ids",
            mode=creative_check_mode,
            requirement="audio_source_ids",
            message="This edit couldn't verify the confirmed camera-audio sources.",
            declaration=declaration,
        )
        skipped.add("audio_source_ids")
    if contract.original_audio is not None and "original_audio" in declaration.declines:
        if _creative_mode(creative_check_mode) != LOG_ONLY:
            raise _decline(
                "original_audio",
                "This edit couldn't verify confirmed camera-audio muting or preservation.",
                declaration=declaration,
            )
        # An adapter that never emits a camera-audio probe (slides) already passed
        # preflight in log_only. Record that and do not demand a receipt later.
        # Classic can emit the probe for montage and narrated, so a missing one
        # stays blocking below. Talking-head and subtitled never emit it; that
        # gap is recorded once the archetype and the receipt are known.
        if "original_audio" not in CLOUD_EVIDENCES.get(declaration.adapter, frozenset()):
            _cloud_creative(
                noted,
                contract,
                name="original_audio_unverified",
                mode=LOG_ONLY,
                requirement="original_audio",
                message="This edit couldn't verify confirmed camera-audio muting or preservation.",
                declaration=declaration,
                expected=contract.original_audio,
                actual=None,
            )
            skipped.add("original_audio")
    if contract.order_required and "order_required" in declaration.declines:
        _cloud_creative(
            noted,
            contract,
            name="order_unverified",
            mode=creative_check_mode,
            requirement="order_required",
            message="This edit couldn't verify the confirmed clip order.",
            declaration=declaration,
        )
        skipped.add("order")
    if contract.require_voiceover and "require_voiceover" in declaration.declines:
        _cloud_creative(
            noted,
            contract,
            name="require_voiceover",
            mode=creative_check_mode,
            requirement="require_voiceover",
            message="This edit needs verified recorded voice evidence.",
            declaration=declaration,
        )
        skipped.add("voice")
    # Renderers report their measured output duration in `duration_s`; receipts
    # additionally carry `actual_duration_s`.  Neither desired timeline nor the
    # requested target is consulted here.
    receipt = variant.get("render_receipt")
    receipt_ok = isinstance(receipt, Mapping) and receipt.get("verified") is True
    evidence = variant.get(CLOUD_EVIDENCE_KEY)
    evidence = evidence if isinstance(evidence, Mapping) else None
    # The strict receipt (guided) and the sibling evidence together are the renderer's
    # proof; evidence is never read from anywhere else.
    proof: Mapping[str, Any] = {**(receipt if receipt_ok else {}), **(evidence or {})}
    actual_duration = (
        proof.get("actual_duration_s")
        if (receipt_ok or evidence is not None)
        else variant.get("duration_s")
    )
    if contract.duration_s is not None:
        if "duration_s" in declaration.declines:
            _cloud_creative(
                noted,
                contract,
                name="duration_unverified",
                mode=creative_check_mode,
                requirement="duration_s",
                message="This edit couldn't keep the confirmed length.",
                declaration=declaration,
                expected=contract.duration_s,
                actual=actual_duration,
            )
        elif length_policy is not None and isinstance(actual_duration, (int, float)):
            from app.services.length_policy_state import check_creator_duration  # noqa: PLC0415

            try:
                check_creator_duration(
                    contract,
                    float(actual_duration),
                    state=length_policy,
                    decline_type=CloudRenderContractError,
                )
            except CloudRenderContractError as exc:
                raise _decline("duration_s", str(exc)) from exc
        elif not _measured_duration(actual_duration):
            # No measured length is an integrity miss, in both modes.
            raise _decline("duration_s", "This edit couldn't keep the confirmed length.")
        elif not _numbers_match(actual_duration, contract.duration_s):
            _cloud_creative(
                noted,
                contract,
                name="duration_drift",
                mode=creative_check_mode,
                requirement="duration_s",
                message="This edit couldn't keep the confirmed length.",
                evidence=True,
                expected=contract.duration_s,
                actual=actual_duration,
            )
    # An ordinary montage or voiceover stores ``resolved_archetype: None``.
    # That is montage, which can emit a receipt. Only talking-head and
    # subtitled are allowed to ship without one.
    archetype = str(variant.get("resolved_archetype") or "montage")
    receiptless = archetype in _RECEIPTLESS_CLASSIC_ARCHETYPES
    if (
        contract.require_voiceover
        and "voice" not in skipped
        and declaration.adapter == "cloud_classic"
        and receiptless
        and _creative_mode(creative_check_mode) == LOG_ONLY
        and not (receipt_ok or evidence is not None)
    ):
        # Talking-head and subtitled renders emit no voice receipt. The archetype
        # gate already let log_only continue; publication records the same gap.
        _cloud_creative(
            noted,
            contract,
            name="require_voiceover_unverified",
            mode=LOG_ONLY,
            requirement="require_voiceover",
            message="This edit needs verified recorded voice evidence.",
            expected=True,
            actual=False,
        )
        skipped.add("voice")
    if (
        contract.original_audio is not None
        and "original_audio" not in skipped
        and declaration.adapter == "cloud_classic"
        and receiptless
        and _creative_mode(creative_check_mode) == LOG_ONLY
        and not (receipt_ok or evidence is not None)
    ):
        # The same receipt-less archetypes cannot prove a confirmed mute or
        # preserve. Preflight already let log_only continue.
        _cloud_creative(
            noted,
            contract,
            name="original_audio_unverified",
            mode=LOG_ONLY,
            requirement="original_audio",
            message="This edit couldn't verify confirmed camera-audio muting or preservation.",
            expected=contract.original_audio,
            actual=None,
        )
        skipped.add("original_audio")
    remaining = any(
        (
            contract.require_voiceover and "voice" not in skipped,
            contract.original_audio is not None and "original_audio" not in skipped,
            bool(contract.exact_texts) and "exact_texts" not in skipped,
            contract.order_required and "order" not in skipped,
        )
    )
    if not remaining:
        return contract
    if not (receipt_ok or evidence is not None):
        # A consumed requirement with no receipt cannot be told apart from a
        # broken export. Camera-audio proof is the same failure.
        raise CloudRenderContractError(
            "This edit has no verified render evidence.",
            decline_reason="evidence_missing",
            alternative=_RETRY,
        )
    receipt = proof
    if contract.require_voiceover and "voice" not in skipped:
        applied = receipt.get("narration_applied")
        if "narration_applied" not in receipt or not isinstance(applied, bool):
            # A consumed voice requirement with no boolean proof is an integrity miss.
            raise _decline(
                "require_voiceover",
                "This edit needs verified recorded voice evidence.",
                evidence=True,
            )
        if applied is not True:
            _cloud_creative(
                noted,
                contract,
                name="require_voiceover",
                mode=creative_check_mode,
                requirement="require_voiceover",
                message="This edit needs verified recorded voice evidence.",
                evidence=True,
                expected=True,
                actual=applied,
            )
    if contract.original_audio is not None and "original_audio" not in skipped:
        audible = _strings(receipt, "source_audio_ids")
        wanted = contract.original_audio
        if audible is None:
            # Missing probe metadata stays blocking in both modes.
            raise _decline(
                "original_audio",
                "This edit couldn't verify confirmed camera-audio muting or preservation.",
                evidence=True,
            )
        if (wanted == "forbid" and audible) or (wanted == "require" and not audible):
            _cloud_creative(
                noted,
                contract,
                name="original_audio_forbid" if wanted == "forbid" else "original_audio_require",
                mode=creative_check_mode,
                requirement="original_audio",
                message="This edit's camera audio does not match what you confirmed.",
                evidence=True,
                expected=wanted,
                actual=list(audible),
            )
    if contract.exact_texts and "exact_texts" not in skipped:
        try:
            _verify_text(contract, receipt, actual_duration)
        except CloudRenderContractError as exc:
            name = _text_deviation_name(str(exc))
            if name is None:
                raise
            _note_or_raise(
                noted,
                contract,
                exc,
                name=name,
                mode=creative_check_mode,
            )
    if contract.order_required and "order" not in skipped:
        actual_order = _strings(receipt, "actual_clip_order")
        if actual_order is None:
            raise _decline(
                "order_required",
                "This edit couldn't verify the confirmed clip order.",
                evidence=True,
            )
        if not order_satisfied(contract.order_ids, actual_order):
            _cloud_creative(
                noted,
                contract,
                name="order_required",
                mode=creative_check_mode,
                requirement="order_required",
                message="This edit couldn't verify the confirmed clip order.",
                evidence=True,
                expected=list(contract.order_ids),
                actual=list(actual_order),
            )
    return contract
