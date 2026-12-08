#!/usr/bin/env python3
"""
PPT Master - Reflex Override Ledger

Validates, persists, and applies logged design-rationale overrides for Reflex
rules under <project_path>/validation/reflex_overrides.json.

Usage:
    Imported by slide_lint.cli.

Examples:
    record_override(project_path, "R-CARD-MONOTONY", ["03_a.svg", "04_b.svg"], "...")

Dependencies:
    workflow_log (standard library only)
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from workflow_log import append_note

from .rules import Finding, RULE_SPECS

OVERRIDES_RELATIVE_PATH = Path("validation/reflex_overrides.json")
MIN_REASON_LENGTH = 15
_TRIVIAL_REASONS = frozenset({
    "ok",
    "okay",
    "ignore",
    "skip",
    "intended",
    "fine",
    "approved",
    "by design",
    "n/a",
    "na",
    "none",
    "test",
    "bypass",
    "looks good",
    "lgtm",
})


def _utc_timestamp() -> str:
    """Return a compact UTC ISO-8601 timestamp."""
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )


def overrides_path(project_path: Path) -> Path:
    """Return the canonical reflex_overrides.json path for a project."""
    return Path(project_path) / OVERRIDES_RELATIVE_PATH


def validate_override_entry(rule_id: str, pages: list[str], reason: str) -> None:
    """Validate that an override targets a Reflex rule with a substantive reason."""
    spec = RULE_SPECS.get(rule_id)
    if spec is None:
        raise ValueError(f"Unknown rule ID: {rule_id!r}")
    if spec.tier != "reflex":
        raise ValueError(
            f"Rule {rule_id} has tier {spec.tier!r}; only 'reflex' rules may be overridden."
        )
    cleaned_pages = [page.strip() for page in pages if page.strip()]
    if not cleaned_pages:
        raise ValueError("--pages must name at least one slide filename (or '*').")

    cleaned_reason = reason.strip()
    if len(cleaned_reason) < MIN_REASON_LENGTH:
        raise ValueError(
            f"Override reason must be at least {MIN_REASON_LENGTH} characters "
            f"(got {len(cleaned_reason)})."
        )
    normalized_reason = re.sub(r"[.!?\s]+$", "", cleaned_reason).casefold()
    if normalized_reason in _TRIVIAL_REASONS:
        raise ValueError(
            f"Override reason {reason!r} is too generic; explain the design rationale."
        )


def load_overrides(project_path: Path) -> list[dict[str, Any]]:
    """Load persisted Reflex overrides if present; return empty list otherwise."""
    path = overrides_path(project_path)
    if not path.is_file():
        return []
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    entries = payload.get("overrides") if isinstance(payload, dict) else None
    if not isinstance(entries, list):
        return []
    return [entry for entry in entries if isinstance(entry, dict)]


def record_override(
    project_path: Path,
    rule_id: str,
    pages: list[str],
    reason: str,
) -> Path:
    """Validate and persist one Reflex override, appending an audit note."""
    cleaned_pages = sorted({page.strip() for page in pages if page.strip()})
    cleaned_reason = reason.strip()
    validate_override_entry(rule_id, cleaned_pages, cleaned_reason)

    path = overrides_path(project_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = load_overrides(project_path)

    new_entry = {
        "rule": rule_id,
        "pages": cleaned_pages,
        "reason": cleaned_reason,
        "recorded_at": _utc_timestamp(),
    }

    updated: list[dict[str, Any]] = []
    replaced = False
    for entry in existing:
        entry_pages = sorted(str(p).strip() for p in entry.get("pages", []) if str(p).strip())
        if entry.get("rule") == rule_id and entry_pages == cleaned_pages:
            updated.append(new_entry)
            replaced = True
        else:
            updated.append(entry)
    if not replaced:
        updated.append(new_entry)

    payload = {
        "schema_version": 1,
        "overrides": updated,
    }
    path.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )

    pages_label = ", ".join(cleaned_pages)
    append_note(
        project_path,
        f"SLIDE_LINT_OVERRIDE rule={rule_id} pages=[{pages_label}] reason={cleaned_reason}",
    )
    return path


def apply_overrides(
    findings: list[Finding],
    overrides: list[dict[str, Any]],
) -> None:
    """Mark matching Reflex findings as overridden in place."""
    if not overrides:
        return
    for finding in findings:
        if finding.tier != "reflex":
            continue
        finding_pages = set(finding.pages)
        for entry in overrides:
            if entry.get("rule") != finding.rule_id:
                continue
            entry_pages = {
                str(p).strip() for p in entry.get("pages", []) if str(p).strip()
            }
            if not entry_pages:
                continue
            if "*" in entry_pages or finding_pages.issubset(entry_pages):
                finding.overridden = True
                finding.override_reason = str(entry.get("reason") or "")
                break
