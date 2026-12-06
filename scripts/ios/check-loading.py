"""Find unreviewed stock indicators in the native app. Run from any directory."""
import re
from pathlib import Path

root = Path(__file__).resolve().parents[2] / "src/apps/ios/Kria"
# The comparison playground intentionally renders the old controls.
pattern = re.compile(r"\b(?:ProgressView|KriaSpinner|UIActivityIndicatorView)\s*\(")
sites = []
for path in sorted(root.rglob("*.swift")):
    if path.relative_to(root).as_posix() == "DesignSystem/LoadingDesignGallery.swift":
        continue
    for number, line in enumerate(path.read_text().splitlines(), 1):
        for match in pattern.finditer(line.partition("//")[0]):
            sites.append(f"{path.relative_to(root)}:{number} {match[0]}")
for site in sites:
    print(site)
print(f"{len(sites)} stock loading indicators in {len({s.split(':')[0] for s in sites})} files")
raise SystemExit(bool(sites))
