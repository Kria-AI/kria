"""Packaged editorial guidance, selected by code rather than user-controlled paths."""

from functools import lru_cache
from pathlib import Path

_SKILLS = frozenset(
    {
        "grounded-hook",
        "edit-story",
        "social-caption",
        "meaningful-moment",
        "edit-improver",
        "intro-design",
        "scene-design",
        "design-glossary-montage",
        "design-glossary-lipsync",
        "design-glossary-voiceover",
        "design-glossary-talk-to-camera",
        "design-glossary-slider",
    }
)
_ROOT = Path(__file__).with_name("skills")


@lru_cache(maxsize=len(_SKILLS))
def load_skill(name: str) -> str:
    """Load a trusted skill body. Missing assets are deployment errors, never silent."""
    if name not in _SKILLS:
        raise ValueError(f"Unknown runtime skill: {name}")
    source = (_ROOT / name / "SKILL.md").read_text(encoding="utf-8")
    if not source.startswith("---\n"):
        raise ValueError(f"Missing skill metadata: {name}")
    _, _, body = source.split("---\n", 2)
    if not body.strip() or len(body) > 6000:
        raise ValueError(f"Invalid runtime skill body: {name}")
    return body.strip()


@lru_cache(maxsize=1)
def load_scene_styles() -> tuple[tuple[str, str], ...]:
    """The scene designer's named styles (`scene-design/styles/*.md`) as (id, guide) pairs."""
    folder = _ROOT / "scene-design" / "styles"
    styles = []
    for path in sorted(folder.glob("*.md")):
        body = path.read_text(encoding="utf-8").strip()
        if not body or len(body) > 3000:
            raise ValueError(f"Invalid scene style: {path.name}")
        styles.append((path.stem, body))
    if not styles:
        raise ValueError("No scene styles packaged")
    return tuple(styles)
