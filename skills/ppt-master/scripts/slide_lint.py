#!/usr/bin/env python3
"""
PPT Master - Slide Slop & Visual Lint Tool

Deterministic, zero-token visual quality and anti-slop gate for slide SVGs.
Combines pure SVG AST + cross-page structure analysis (Layer A) with optional
Chromium DOM bounding-box and WCAG pixel contrast checks (Layer B) under a
Floor / Reflex / Finish tier system.

Usage:
    python3 scripts/slide_lint.py <project_path> [options]

Examples:
    python3 scripts/slide_lint.py projects/demo
    python3 scripts/slide_lint.py projects/demo --quick-generate
    python3 scripts/slide_lint.py projects/demo --override R-CARD-MONOTONY --pages 03_a.svg,04_b.svg,05_c.svg --reason "Comparison series requested by user outline."

Dependencies:
    Standard library for Layer A; optional Playwright + Pillow for Layer B.
"""

from __future__ import annotations

import sys
from pathlib import Path

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from attribution_guard import require_skill_integrity  # noqa: E402
from console_encoding import configure_utf8_stdio  # noqa: E402

configure_utf8_stdio()

from slide_lint.cli import main  # noqa: E402

if __name__ == "__main__":
    require_skill_integrity()
    raise SystemExit(main())
