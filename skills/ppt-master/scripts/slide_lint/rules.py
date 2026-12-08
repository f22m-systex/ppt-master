#!/usr/bin/env python3
"""
PPT Master - Slide Lint Rule Registry & Data Model

Defines the Floor / Reflex / Finish tiers, canonical rule metadata, and the
Finding record shared by Layer A (AST) and Layer B (Chromium DOM + PNG).

Usage:
    Imported by slide_lint modules.

Examples:
    from slide_lint.rules import RULE_SPECS, Finding

Dependencies:
    None (standard library only)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

Tier = Literal["floor", "reflex", "finish"]
Scope = Literal["page", "deck"]


@dataclass(frozen=True)
class RuleSpec:
    """Metadata describing one deterministic slide-lint rule."""

    id: str
    tier: Tier
    scope: Scope
    summary: str


@dataclass
class Finding:
    """One concrete rule hit emitted by Layer A or Layer B."""

    rule_id: str
    tier: Tier
    pages: list[str]
    element: str
    message: str
    evidence: dict[str, Any] = field(default_factory=dict)
    overridden: bool = False
    override_reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize the finding to a JSON-safe dictionary."""
        return {
            "rule_id": self.rule_id,
            "tier": self.tier,
            "pages": list(self.pages),
            "element": self.element,
            "message": self.message,
            "evidence": self.evidence,
            "overridden": self.overridden,
            "override_reason": self.override_reason,
        }


_RULES: tuple[RuleSpec, ...] = (
    # Floor: hard-blocking, never overridable
    RuleSpec(
        id="F-BLANK",
        tier="floor",
        scope="page",
        summary="Rendered PNG is >= 99% monochrome background (blank or broken slide).",
    ),
    RuleSpec(
        id="F-OOB",
        tier="floor",
        scope="page",
        summary="Visible non-background/non-decoration element extends outside viewBox > 2.5px.",
    ),
    RuleSpec(
        id="F-TEXT-OVERLAP",
        tier="floor",
        scope="page",
        summary="Two distinct visible <text> bounding boxes intersect significantly.",
    ),
    RuleSpec(
        id="F-TEXT-OVERFLOW",
        tier="floor",
        scope="page",
        summary="Visible <text> extends outside its ancestor data-pptx-bounds or card > 4px.",
    ),
    RuleSpec(
        id="F-CONTRAST",
        tier="floor",
        scope="page",
        summary="Rendered WCAG 2.1 text contrast falls below 4.5:1 (normal) or 3.0:1 (large).",
    ),
    RuleSpec(
        id="F-BUSY-BG",
        tier="floor",
        scope="page",
        summary="Text sits over high-variance imagery without an adequate scrim (contrast < 6.0).",
    ),
    RuleSpec(
        id="F-IMG-BROKEN",
        tier="floor",
        scope="page",
        summary="<image> failed to load (naturalWidth == 0) or is stretched > 1.25x.",
    ),
    # Reflex: default-blocking (exit 2), overridable via logged rationale
    RuleSpec(
        id="R-CARD-MONOTONY",
        tier="reflex",
        scope="deck",
        summary=">= 3 consecutive content slides repeat the same peer card-grid fingerprint.",
    ),
    RuleSpec(
        id="R-SHADOW-SPAM",
        tier="reflex",
        scope="page",
        summary="> 3 shadowed elements on a slide, or >= 3 peer cards on light canvas all shadowed.",
    ),
    RuleSpec(
        id="R-EYEBROW-PILL",
        tier="reflex",
        scope="deck",
        summary="Decorative eyebrow pill above title repeats across >= 3 consecutive or > 50% content slides.",
    ),
    RuleSpec(
        id="R-BREATHING-CLUTTER",
        tier="reflex",
        scope="page",
        summary="Slide marked 'breathing' has >= 3 rounded cards or >= 8 visible <text> blocks.",
    ),
    RuleSpec(
        id="R-HIERARCHY-FLAT",
        tier="reflex",
        scope="page",
        summary="Content slide max/body font-size ratio is < 1.35x.",
    ),
    RuleSpec(
        id="R-CJK-TRACKING",
        tier="reflex",
        scope="page",
        summary="CJK text has letter-spacing / font-size > 0.05.",
    ),
    RuleSpec(
        id="R-DENSITY-FLATLINE",
        tier="reflex",
        scope="deck",
        summary=">= 5 consecutive content slides in an 8+ content-slide deck stay within < 0.08 coverage spread.",
    ),
    # Finish: advisory polish, never blocks
    RuleSpec(
        id="P-ALIGN-DRIFT",
        tier="finish",
        scope="page",
        summary="Sibling cards or root groups drift by 1.5px < |delta| <= 6px on a shared axis.",
    ),
    RuleSpec(
        id="P-GRID-GUTTER",
        tier="finish",
        scope="page",
        summary="Horizontal row of >= 3 peer cards has uneven horizontal gaps.",
    ),
    RuleSpec(
        id="P-LEADING-TIGHT",
        tier="finish",
        scope="page",
        summary="Positioned <tspan dy> is tighter than 1.10 * font-size.",
    ),
    RuleSpec(
        id="P-VOID-IMBALANCE",
        tier="finish",
        scope="page",
        summary="Dense content slide packs content into < 45% height leaving > 40% bottom void.",
    ),
)

RULE_SPECS: dict[str, RuleSpec] = {spec.id: spec for spec in _RULES}
