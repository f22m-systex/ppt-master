#!/usr/bin/env python3
"""
PPT Master - Slide Lint CLI Implementation

Parses CLI arguments, orchestrates Layer A (AST) and Layer B (DOM+PNG) checks,
manages Reflex overrides, writes validation/visual_lint_report.json, and
returns exit code 0 (pass), 1 (Floor / error), or 2 (unresolved Reflex).

Usage:
    Invoked via scripts/slide_lint.py.

Examples:
    python3 scripts/slide_lint.py projects/demo
    python3 scripts/slide_lint.py projects/demo --quick-generate
    python3 scripts/slide_lint.py projects/demo --override R-CARD-MONOTONY --pages 03_a.svg,04_b.svg,05_c.svg --reason "..."

Dependencies:
    Standard library; optional Playwright + Pillow for Layer B.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from attribution_guard import require_skill_integrity
from slide_roster import discover_slide_svgs

from .ast_slop import analyze_ast_deck
from .dom_render_lint import DomLintResult, run_dom_lint
from .overrides import apply_overrides, load_overrides, record_override
from .report import build_report, print_compact_summary, write_report


def _resolve_project_and_svg_dir(raw_target: str) -> tuple[Path, Path]:
    """Resolve raw target (project root or svg_output dir) to (project_path, svg_dir)."""
    target = Path(raw_target).resolve()
    if not target.is_dir():
        raise FileNotFoundError(f"Target directory not found: {target}")
    if target.name == "svg_output":
        return target.parent, target
    svg_dir = target / "svg_output"
    if svg_dir.is_dir():
        return target, svg_dir
    raise FileNotFoundError(f"No svg_output/ directory found under: {target}")


def _select_pages(svg_dir: Path, requested: list[str] | None) -> list[Path]:
    """Discover slide SVGs in numeric roster order, optionally filtered by tokens."""
    all_svgs = discover_slide_svgs(svg_dir)
    if not all_svgs:
        raise FileNotFoundError(f"No SVG slides found in: {svg_dir}")
    if not requested:
        return all_svgs

    tokens = [part.strip() for item in requested for part in item.split(",") if part.strip()]
    if "*" in tokens:
        return all_svgs

    selected: list[Path] = []
    seen: set[Path] = set()
    for token in tokens:
        match = next(
            (p for p in all_svgs if p.name == token or p.stem == token or p.name.startswith(token)),
            None,
        )
        if match is None:
            raise ValueError(f"No SVG slide matches token {token!r} in {svg_dir}")
        if match not in seen:
            selected.append(match)
            seen.add(match)
    return selected


def build_parser() -> argparse.ArgumentParser:
    """Build the command-line argument parser."""
    parser = argparse.ArgumentParser(
        description="Deterministic anti-slop and visual quality linter for PPT Master slides.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Exit codes:\n"
            "  0  All Floor and unresolved Reflex checks passed (Finish is advisory)\n"
            "  1  Floor violation detected, or invalid input / CLI error\n"
            "  2  No Floor hits, but unresolved Reflex violation(s) remain"
        ),
    )
    parser.add_argument(
        "project_path",
        help="Path to project directory (containing svg_output/) or svg_output/ itself.",
    )
    parser.add_argument(
        "--stage",
        choices=("early", "final"),
        default="final",
        help="Check stage ('early' or 'final', default: final).",
    )
    parser.add_argument(
        "--pages",
        nargs="+",
        default=None,
        help="Page tokens to check or override (space- or comma-separated, or '*').",
    )
    parser.add_argument(
        "--quick-generate",
        action="store_true",
        help="Ignore spec_lock.md for lockless Quick Generate projects.",
    )
    parser.add_argument(
        "--no-dom",
        action="store_true",
        help="Run Layer A pure SVG AST checks only (skip Playwright DOM + PNG).",
    )
    parser.add_argument(
        "--server-url",
        default=None,
        help="Explicit live-preview server URL (optional; defaults to serverless route).",
    )
    parser.add_argument(
        "--save-png",
        action="store_true",
        help="Save rendered PNGs into <project_path>/.preview/ during DOM lint.",
    )
    parser.add_argument(
        "--json-output",
        default=None,
        help="Override JSON report path (default: <project_path>/validation/visual_lint_report.json).",
    )
    parser.add_argument(
        "--override",
        default=None,
        metavar="RULE_ID",
        help="Record a design-rationale override for a Reflex rule and exit.",
    )
    parser.add_argument(
        "--reason",
        default=None,
        help="Substantive design rationale (>= 15 chars) required with --override.",
    )
    parser.add_argument(
        "--list-overrides",
        action="store_true",
        help="Print recorded Reflex overrides for the project and exit.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run the slide_lint CLI entry point."""
    require_skill_integrity()
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        project_path, svg_dir = _resolve_project_and_svg_dir(args.project_path)
    except FileNotFoundError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1

    if args.list_overrides:
        overrides = load_overrides(project_path)
        print(json.dumps({"overrides": overrides}, indent=2, ensure_ascii=False))
        return 0

    if args.override:
        if not args.reason:
            print("[ERROR] --override requires --reason <text>", file=sys.stderr)
            return 1
        if not args.pages:
            print("[ERROR] --override requires --pages <slide1,slide2,...> (or '*')", file=sys.stderr)
            return 1
        tokens = [part.strip() for item in args.pages for part in item.split(",") if part.strip()]
        if "*" in tokens:
            override_pages = ["*"]
        else:
            try:
                override_pages = [p.name for p in _select_pages(svg_dir, tokens)]
            except (FileNotFoundError, ValueError) as exc:
                print(f"[ERROR] {exc}", file=sys.stderr)
                return 1
        try:
            out_file = record_override(project_path, args.override.strip(), override_pages, args.reason)
        except ValueError as exc:
            print(f"[ERROR] {exc}", file=sys.stderr)
            return 1
        print(f"[OK] Recorded Reflex override for {args.override.strip()} -> {out_file}")
        return 0

    try:
        svg_paths = _select_pages(svg_dir, args.pages)
    except (FileNotFoundError, ValueError) as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1

    findings, ast_contexts = analyze_ast_deck(
        project_path,
        svg_paths,
        quick_generate=args.quick_generate,
    )

    if args.no_dom:
        dom_result = DomLintResult(available=False, skip_reason="disabled by --no-dom")
    else:
        dom_result = run_dom_lint(
            project_path,
            svg_paths,
            ast_contexts,
            server_url=args.server_url,
            save_png=args.save_png,
        )
        findings.extend(dom_result.findings)

    overrides = load_overrides(project_path)
    apply_overrides(findings, overrides)

    report = build_report(
        project_path=project_path,
        stage=args.stage,
        quick_generate=args.quick_generate,
        dom_enabled=dom_result.available,
        dom_skip_reason=dom_result.skip_reason,
        pages_checked=[p.name for p in svg_paths],
        findings=findings,
        overrides=overrides,
        page_metrics=dom_result.page_metrics,
    )

    report_path = (
        Path(args.json_output).resolve()
        if args.json_output
        else project_path / "validation" / "visual_lint_report.json"
    )
    write_report(report, report_path)
    print_compact_summary(report, report_path)
    return int(report["exit_code"])
