"""Route by the requested output unit, independently of the input extent."""
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parent
SCALES = {
    "nuclear": "cell", "cell": "cell",
    "structure": "structure",
    "wsi": "wsi",
}
TRIGGERS = {
    "cell": r"\b(?:nucle(?:i|us|ar)|cells?|cellular|mito(?:sis|ses|tic))\b",
    "structure": r"\b(?:structures?|glands?|ducts?|compartments?|glomerul(?:us|i)|vessels?|regions?|lesions?|heatmaps?)\b",
    "wsi": r"\b(?:slide[- ]level|wsi[- ]level|whole[- ]slide[- ]level|slide classification|slide diagnosis|slide subtype|slide prediction|(?:classify|diagnose|grade) (?:the |this )?(?:whole )?(?:slide|wsi))\b",
}


def select(query, scales=()):
    """Explicit endpoint scales take precedence over natural-language hints."""
    if scales:
        if any(not isinstance(scale, str) or scale not in SCALES for scale in scales):
            raise ValueError("Use nuclear, cell, structure or wsi for each requested output")
        return tuple(dict.fromkeys(SCALES[scale] for scale in scales))
    matches = [name for name, pattern in TRIGGERS.items() if re.search(pattern, query, re.I)]
    # Tissue alone describes a compartment unless the requested unit is a slide or cell.
    if not matches and re.search(r"\btissue\b", query, re.I):
        matches.append("structure")
    if not matches and re.search(r"\b(?:wsi|whole[- ]slide|slide)\b", query, re.I):
        matches.append("wsi")
    return tuple(matches)


def skill_path(name):
    if name not in TRIGGERS:
        raise ValueError("Unknown pathology skill")
    return f"pathology_harness/skills/{name}/SKILL.md"


def guidance(name):
    return (ROOT.parent / skill_path(name)).read_text(encoding="utf-8")


def required_documents(scales, *, virtual=False, benchmark=False):
    paths = {"pathology_harness/harness.py", "pathology_harness/model_catalog.md"}
    paths.update(skill_path(name) for name in select("", scales))
    if virtual:
        paths.add("pathology_harness/virtual_scanning.md")
    if benchmark:
        paths.add("pathology_harness/benchmark_sessions.py")
        paths.add("pathology_harness/benchmark_prompts.md")
    return paths
