"""Description-change classification on top of SIR presentation diffs."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class DescriptionDiffClassification:
    kind: str  # "UNCHANGED" | "TEXT_ADDED" | "TEXT_REMOVED" | "TEXT_REWORDED"
    severity: str  # "none" | "low" | "medium" | "high"


def classify_description_change(old_desc: str, new_desc: str) -> DescriptionDiffClassification:
    """Classify a description change detected via SIR Merkle diff without raw SQL parsing."""
    old_clean = (old_desc or "").strip()
    new_clean = (new_desc or "").strip()
    if old_clean == new_clean:
        return DescriptionDiffClassification(kind="UNCHANGED", severity="none")
    if not old_clean and new_clean:
        return DescriptionDiffClassification(kind="TEXT_ADDED", severity="low")
    if old_clean and not new_clean:
        return DescriptionDiffClassification(kind="TEXT_REMOVED", severity="high")
    return DescriptionDiffClassification(kind="TEXT_REWORDED", severity="medium")
