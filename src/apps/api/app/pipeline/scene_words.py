"""The words a made scene shows, and the same scene with the creator's words (KRI-1713).

A scene's words are the strings of its stored document a viewer reads. Changing them calls no
model: the edited document goes through the same gates as a designed one before it is rendered
again (``check_scene_doc``, then the fit and emoji rules of ``scene_design_rules``), so a word
that cannot fit its box is refused with its key and never drawn smaller or cut.

Numbers a part counts (a big number's value, a counter) and structure (a formation, shirt
numbers) are not words: changing them changes the design, which is what Edit prompt is for.
"""

from __future__ import annotations

import copy
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from app.pipeline import scene_design_rules as rules
from app.pipeline.scene_doc import (
    BigNumberPart,
    ComparisonPart,
    GroupNode,
    ListPart,
    PitchPart,
    RoutePart,
    SceneDoc,
    SceneIssue,
    TextNode,
    check_scene_doc,
    expand_part,
)

# The checker refusals a word change can cause; any other refusal is reported as `not_drawable`.
WORD_CODES = frozenset(
    {"text_overflow", "emoji_not_offered", "glyphs_missing", "text_in_caption_zone", "empty_words"}
)


@dataclass(frozen=True)
class SceneWord:
    """``key`` is the word's JSON path in the document, the handle an edit names."""

    key: str
    text: str
    max_chars: int


@dataclass(frozen=True)
class Reworded:
    """The checked document with the new words, or why not (``issues`` keyed by word)."""

    doc: dict[str, Any] | None
    issues: tuple[SceneIssue, ...] = ()


def _part_words(node: Any, path: str) -> Iterator[SceneWord]:
    if isinstance(node, TextNode):
        if node.counter is None and node.text:
            yield SceneWord(f"{path}.text", node.text, 120)
    elif isinstance(node, ListPart):
        for index, item in enumerate(node.items):
            yield SceneWord(f"{path}.items.{index}", item, 60)
    elif isinstance(node, BigNumberPart):
        if node.label:
            yield SceneWord(f"{path}.label", node.label, 80)
    elif isinstance(node, RoutePart):
        for name in ("start_label", "end_label"):
            if label := getattr(node, name):
                yield SceneWord(f"{path}.{name}", label, 24)
    elif isinstance(node, ComparisonPart):
        for side in ("left", "right"):
            for field in ("title", "value"):
                yield SceneWord(
                    f"{path}.{side}.{field}",
                    getattr(getattr(node, side), field),
                    30 if field == "title" else 20,
                )
        if node.vs_label:
            yield SceneWord(f"{path}.vs_label", node.vs_label, 4)
    elif isinstance(node, PitchPart):
        for index, player in enumerate(node.players or []):
            if player.name:
                yield SceneWord(f"{path}.players.{index}.name", player.name, 14)


def _walk(nodes: list[Any], prefix: str) -> Iterator[SceneWord]:
    for index, node in enumerate(nodes):
        path = f"{prefix}.{index}"
        yield from _part_words(node, path)
        if isinstance(node, GroupNode):
            yield from _walk(node.children, f"{path}.children")


def scene_words(doc: SceneDoc) -> list[SceneWord]:
    return list(_walk(doc.nodes, "nodes"))


def parse_stored(raw: Mapping[str, Any]) -> SceneDoc | None:
    """The stored document under today's schema; None when an older schema made it."""
    try:
        return SceneDoc.model_validate(raw)
    except ValidationError:
        return None


def _set(document: dict[str, Any], key: str, text: str | None) -> None:
    *parents, last = key.split(".")
    target: Any = document
    for part in parents:
        target = target[int(part)] if isinstance(target, list) else target[part]
    if isinstance(target, list):
        target[int(last)] = text
    else:
        target[last] = text


def _remove_lines(
    nodes: list[dict[str, Any]], prefix: str, cleared: set[str], duration: int
) -> None:
    """Visit original indices backwards so one removal never retargets a sibling edit."""
    for index in reversed(range(len(nodes))):
        node = nodes[index]
        path = f"{prefix}.{index}"
        if node["type"] == "group":
            _remove_lines(node["children"], f"{path}.children", cleared, duration)
            if not node["children"]:
                nodes.pop(index)
        elif node["type"] == "text" and f"{path}.text" in cleared:
            nodes.pop(index)
        elif node["type"] == "list":
            items = [
                item for i, item in enumerate(node["items"]) if f"{path}.items.{i}" not in cleared
            ]
            if not items:
                nodes.pop(index)
            elif len(items) == 1:
                # A designed list needs two rows. Keep the last row's layout and entrance
                # as ordinary primitives, without changing what the designer can generate.
                part = ListPart.model_validate(node).model_copy(update={"items": items})
                nodes[index] = expand_part(part, duration).model_dump(mode="json")
            else:
                node["items"] = items


def _drawn(doc: SceneDoc, edits: Mapping[str, str]) -> Reworded:
    """``doc`` with ``edits`` set, refused by the checker or by the fit and emoji rules."""
    document = copy.deepcopy(doc.model_dump(mode="json"))
    cleared = {key for key, value in edits.items() if not value}
    for key, value in edits.items():
        if value:
            _set(document, key, value)
        elif key.endswith((".label", ".start_label", ".end_label", ".vs_label", ".name")):
            _set(document, key, None)
        elif not key.endswith(".text") and ".items." not in key:
            return Reworded(None, (SceneIssue("empty_words", key, "required field"),))
    if cleared:
        _remove_lines(document["nodes"], "nodes", cleared, doc.duration_frames)
        if not document["nodes"]:
            return Reworded(None, (SceneIssue("empty_words", min(cleared), "empty scene"),))
    check = check_scene_doc(document)
    if not check.ok:
        return Reworded(None, check.errors)
    assert check.doc is not None
    found = rules.fit_issues(check.doc) + rules.emoji_issues(check.doc)
    return Reworded(None if found else check.doc.model_dump(mode="json"), tuple(found))


def _owner(doc: SceneDoc, issue: SceneIssue, edits: Mapping[str, str]) -> str:
    """The edited word an issue is about. The checker reports a text node at the node and a
    part's generated text at the part, so two edited rows of one list share that path: then the
    word is the one that fails on its own."""
    owned = [key for key in edits if key == issue.path or key.startswith(f"{issue.path}.")]
    if len(owned) > 1:
        alone = [
            key
            for key in owned
            if any(i.code == issue.code for i in _drawn(doc, {key: edits[key]}).issues)
        ]
        owned = alone or owned
    return owned[0] if owned else ""


def reword(raw: Mapping[str, Any], edits: Mapping[str, str]) -> Reworded:
    """``raw`` with each ``edits`` key set to its text, checked as a designed scene would be."""
    doc = parse_stored(raw)
    if doc is None:
        return Reworded(None, (SceneIssue("scene_outdated", "", "made by an older scene schema"),))
    words = {word.key: word for word in scene_words(doc)}
    issues: list[SceneIssue] = []
    cleaned: dict[str, str] = {}
    for key, text in edits.items():
        word = words.get(key)
        value = text.strip()
        if word is None:
            issues.append(SceneIssue("unknown_word", key, "not a word of this scene"))
        elif len(value) > word.max_chars:
            issues.append(SceneIssue("word_too_long", key, str(word.max_chars)))
        elif value != word.text:
            cleaned[key] = value
    if issues:
        return Reworded(None, tuple(issues))
    if not cleaned:
        return Reworded(None, (SceneIssue("words_unchanged", "", "nothing changed"),))
    drawn = _drawn(doc, cleaned)
    return Reworded(
        drawn.doc,
        tuple(
            SceneIssue(
                issue.code if issue.code in WORD_CODES else "not_drawable",
                _owner(doc, issue, cleaned),
                issue.message,
            )
            for issue in drawn.issues
        ),
    )
