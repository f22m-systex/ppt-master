#!/usr/bin/env python3
"""
PPT Master - Slide Slop & Visual Lint Package

Deterministic, zero-token visual quality and anti-slop linter combining pure
SVG AST checks (Layer A) with optional Chromium DOM + PNG measurements (Layer B)
under a Floor / Reflex / Finish gate model.

Usage:
    Invoked via scripts/slide_lint.py or imported as slide_lint.

Examples:
    from slide_lint.cli import main

Dependencies:
    Standard library for Layer A; optional Playwright + Pillow for Layer B.
"""

from __future__ import annotations

from .rules import Finding, RULE_SPECS, RuleSpec, Tier

__all__ = [
    "Finding",
    "RULE_SPECS",
    "RuleSpec",
    "Tier",
]
