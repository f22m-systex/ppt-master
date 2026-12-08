#!/usr/bin/env python3
"""
PPT Master - Slide Lint Report Builder & Terminal Summary Formatter

Builds the machine-readable visual_lint_report.json payload and formats a
compact, token-safe terminal summary for agent consumption.

Usage:
    Imported by slide_lint.cli.

Examples:
    report = build_report(...)
    print_compact_summary(report, report_path)

Dependencies:
    None (standard library only)
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .rules import Finding


def _utc_timestamp() -> str:
    """Return a compact UTC ISO-8601 timestamp."""
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )


def compute_counts_and_exit_code(findings: list[Finding]) -> tuple[dict[str, int], int]:
    """Compute tier counts and the deterministic exit code (0, 1, or 2)."""
    floor_count = sum(1 for f in findings if f.tier == "floor")
    reflex_unresolved = sum(1 for f in findings if f.tier == "reflex" and not f.overridden)
    reflex_overridden = sum(1 for f in findings if f.tier == "reflex" and f.overridden)
    finish_count = sum(1 for f in findings if f.tier == "finish")

    if floor_count > 0:
        exit_code = 1
    elif reflex_unresolved > 0:
        exit_code = 2
    else:
        exit_code = 0

    return {
        "floor": floor_count,
        "reflex_unresolved": reflex_unresolved,
        "reflex_overridden": reflex_overridden,
        "finish": finish_count,
    }, exit_code


def build_report(
    *,
    project_path: Path,
    stage: str,
    quick_generate: bool,
    dom_enabled: bool,
    dom_skip_reason: str | None,
    pages_checked: list[str],
    findings: list[Finding],
    overrides: list[dict[str, Any]],
    page_metrics: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Assemble the complete JSON report dictionary."""
    counts, exit_code = compute_counts_and_exit_code(findings)
    return {
        "schema_version": 1,
        "generated_at": _utc_timestamp(),
        "project": str(project_path),
        "stage": stage,
        "quick_generate": quick_generate,
        "dom_enabled": dom_enabled,
        "dom_skip_reason": dom_skip_reason,
        "pages_checked": list(pages_checked),
        "counts": counts,
        "exit_code": exit_code,
        "findings": [f.to_dict() for f in findings],
        "overrides": list(overrides),
        "page_metrics": page_metrics,
    }


def write_report(report: dict[str, Any], output_path: Path) -> Path:
    """Persist visual_lint_report.json to disk."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps(report, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return output_path


def print_compact_summary(
    report: dict[str, Any],
    report_path: Path,
    *,
    max_lines: int = 25,
) -> None:
    """Print a concise, token-safe terminal summary of lint results."""
    counts = report["counts"]
    dom_status = "enabled" if report["dom_enabled"] else f"skipped ({report['dom_skip_reason']})"
    pages_n = len(report["pages_checked"])

    reflex_label = f"{counts['reflex_unresolved']}"
    if counts["reflex_overridden"]:
        reflex_label += f" ({counts['reflex_overridden']} overridden)"

    print(
        f"[SLIDE-LINT] {pages_n} pages | stage={report['stage']} | "
        f"DOM+PNG: {dom_status} | Floor: {counts['floor']} | "
        f"Reflex: {reflex_label} | Finish: {counts['finish']}"
    )

    findings = report.get("findings", [])
    ordered = (
        [f for f in findings if f["tier"] == "floor"]
        + [f for f in findings if f["tier"] == "reflex" and not f["overridden"]]
        + [f for f in findings if f["tier"] == "finish"]
        + [f for f in findings if f["tier"] == "reflex" and f["overridden"]]
    )

    shown = 0
    for item in ordered:
        if shown >= max_lines:
            remaining = len(ordered) - shown
            print(f"  ... ({remaining} more findings in {report_path})")
            break
        tier_tag = item["tier"].upper()
        if item["overridden"]:
            tier_tag = "REFLEX[OVR]"
        pages = item["pages"]
        page_label = pages[0] if len(pages) == 1 else f"{pages[0]}..{pages[-1]} ({len(pages)}p)"
        print(
            f"  {tier_tag:<11} [{item['rule_id']}] {page_label} {item['element']} — {item['message']}"
        )
        shown += 1

    print(f"Report: {report_path}")
