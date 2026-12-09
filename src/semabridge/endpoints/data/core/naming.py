"""Platform Naming Rules & Cumulative Rename History Tracker."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, List, Mapping, Optional, Tuple


@dataclass(frozen=True)
class RenameRecord:
    logical_id: str
    source_name: str
    deployed_name: str
    previous_deployed_name: Optional[str] = None
    reason: str = "platform_normalization"


@dataclass(frozen=True)
class CumulativeNamePlan:
    active_names: Dict[str, str]
    retired_names: Tuple[str, ...]
    renames: Tuple[RenameRecord, ...] = field(default_factory=tuple)


def to_snake_identifier(raw: str, max_len: int = 120) -> str:
    text = str(raw or "").strip()
    has_pct = "%" in text
    text = text.replace("%", "_pct_")
    if has_pct:
        text = re.sub(r"([a-z0-9])(?=[A-Z][A-Za-z0-9])", r"\1_", text)
        text = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", text)
    text = re.sub(r"[^A-Za-z0-9]+", "_", text)
    text = re.sub(r"_+", "_", text).strip("_").lower()
    if not text:
        text = "field"
    if text[0].isdigit():
        text = f"f_{text}"
    return text[:max_len]


def to_upper_identifier(raw: str, max_len: int = 120) -> str:
    return to_snake_identifier(raw, max_len=max_len).upper()


def plan_target_names(
    items: List[Tuple[str, str]],
    *,
    case_style: str = "snake",  # "snake" | "upper" | "preserve"
    prior_active_names: Optional[Mapping[str, str]] = None,
    prior_retired_names: Sequence[str] | Tuple[str, ...] = (),
    overrides: Optional[Mapping[str, str]] = None,
) -> CumulativeNamePlan:
    """Assign collision-free target identifiers and record cumulative rename history."""
    from typing import Sequence  # local typing alias

    prior = dict(prior_active_names or {})
    user_overrides = dict(overrides or {})
    used: set[str] = set()
    active: Dict[str, str] = {}
    retired: set[str] = {str(n) for n in prior_retired_names if n}
    renames: List[RenameRecord] = []

    for logical_id, source_name in items:
        explicit = user_overrides.get(logical_id)
        if explicit:
            base = explicit.strip()
            reason = "user_override"
        elif case_style == "upper":
            base = to_upper_identifier(source_name)
            reason = "snowflake_identifier"
        elif case_style == "preserve":
            base = source_name.strip() or logical_id
            reason = "preserved"
        else:
            base = to_snake_identifier(source_name)
            reason = "databricks_snake_case"

        candidate = base
        suffix = 2
        while candidate.casefold() in used:
            candidate = f"{base}_{suffix}"
            suffix += 1
            reason = "collision_disambiguation"

        used.add(candidate.casefold())
        active[logical_id] = candidate

        prev = prior.get(logical_id)
        if prev and prev != candidate:
            retired.add(prev)
            renames.append(
                RenameRecord(
                    logical_id=logical_id,
                    source_name=source_name,
                    deployed_name=candidate,
                    previous_deployed_name=prev,
                    reason=reason,
                )
            )
        elif candidate != source_name:
            renames.append(
                RenameRecord(
                    logical_id=logical_id,
                    source_name=source_name,
                    deployed_name=candidate,
                    previous_deployed_name=None,
                    reason=reason,
                )
            )

    # Any previously deployed logical object removed in this revision also retires its name
    for old_id, old_name in prior.items():
        if old_id not in active:
            retired.add(old_name)

    retired -= set(active.values())
    return CumulativeNamePlan(
        active_names=active,
        retired_names=tuple(sorted(retired)),
        renames=tuple(renames),
    )

