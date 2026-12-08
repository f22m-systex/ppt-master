#!/usr/bin/env python3
"""Unit and integration tests for scripts/slide_lint.py and slide_lint/."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from slide_lint.cli import main as slide_lint_main  # noqa: E402

SLIDE_LINT_SCRIPT = SCRIPTS_DIR / "slide_lint.py"

try:
    import playwright  # noqa: F401
    HAS_PLAYWRIGHT = True
except ImportError:
    HAS_PLAYWRIGHT = False


def _svg_doc(
    body: str,
    *,
    role: str = "content",
    defs: str = "",
    width: int = 1280,
    height: int = 720,
) -> str:
    defs_block = f"<defs>{defs}</defs>" if defs else ""
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
        f'data-pptx-page-role="{role}" font-family="Arial, sans-serif">'
        f"{defs_block}{body}</svg>"
    )


def _write_slide(project: Path, filename: str, content: str) -> Path:
    svg_dir = project / "svg_output"
    svg_dir.mkdir(parents=True, exist_ok=True)
    path = svg_dir / filename
    path.write_text(content, encoding="utf-8")
    return path


def _read_report(project: Path) -> dict:
    return json.loads((project / "validation" / "visual_lint_report.json").read_text(encoding="utf-8"))


def _three_card_slide(
    *,
    shadowed: bool = False,
    eyebrow: bool = False,
    y_offsets: tuple[int, int, int] = (180, 180, 180),
    x_positions: tuple[int, int, int] = (60, 460, 860),
) -> str:
    defs = (
        '<filter id="softShadow" x="-15%" y="-20%" width="130%" height="150%">'
        '<feDropShadow dx="0" dy="6" stdDeviation="8" flood-color="#000000" flood-opacity="0.10"/>'
        "</filter>"
        if shadowed
        else ""
    )
    filt = ' filter="url(#softShadow)"' if shadowed else ""
    eyebrow_block = (
        '<g id="eyebrow" data-pptx-bounds="60 36 160 30">'
        '<rect x="60" y="36" width="140" height="28" rx="14" fill="#DBEAFE"/>'
        '<text x="76" y="55" font-size="13" font-weight="bold" fill="#1D4ED8">KEY METRICS</text>'
        "</g>"
        if eyebrow
        else ""
    )
    cards = []
    for idx in range(3):
        cx = x_positions[idx]
        cy = y_offsets[idx]
        cards.append(
            f'<g id="card-{idx + 1}" data-pptx-bounds="{cx} {cy} 360 400">'
            f'<rect x="{cx}" y="{cy}" width="360" height="400" rx="16" fill="#F1F5F9"{filt}/>'
            f'<text x="{cx + 28}" y="{cy + 64}" font-size="24" font-weight="bold" fill="#0F172A">Metric {idx + 1}</text>'
            f'<text x="{cx + 28}" y="{cy + 116}" font-size="18" fill="#334155">Supporting analysis point.</text>'
            "</g>"
        )
    body = (
        '<rect id="bg" data-pptx-role="background" x="0" y="0" width="1280" height="720" fill="#FFFFFF"/>'
        + eyebrow_block
        + '<g id="header" data-pptx-bounds="60 72 900 72">'
        '<text x="60" y="122" font-size="38" font-weight="bold" fill="#0F172A">Quarterly Performance</text>'
        "</g>"
        + "".join(cards)
    )
    return _svg_doc(body, defs=defs)


class LayerAAstSlopTests(unittest.TestCase):
    def test_card_monotony_triggers_at_three_consecutive(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            _write_slide(
                project,
                "01_cover.svg",
                _svg_doc(
                    '<rect data-pptx-role="background" x="0" y="0" width="1280" height="720" fill="#0F172A"/>'
                    '<g id="title" data-pptx-bounds="80 260 1100 120">'
                    '<text x="80" y="340" font-size="56" font-weight="bold" fill="#FFFFFF">Annual Deck</text>'
                    "</g>",
                    role="cover",
                ),
            )
            _write_slide(project, "02_a.svg", _three_card_slide())
            _write_slide(project, "03_b.svg", _three_card_slide())

            # Two consecutive identical card grids should pass
            rc_two = slide_lint_main([str(project), "--no-dom"])
            self.assertEqual(rc_two, 0)

            # Third consecutive identical card grid triggers R-CARD-MONOTONY (exit 2)
            _write_slide(project, "04_c.svg", _three_card_slide())
            rc_three = slide_lint_main([str(project), "--no-dom"])
            self.assertEqual(rc_three, 2)
            report = _read_report(project)
            rule_ids = [f["rule_id"] for f in report["findings"]]
            self.assertIn("R-CARD-MONOTONY", rule_ids)

    def test_shadow_spam_and_clean_threshold(self) -> None:
        defs = (
            '<filter id="softShadow" x="-15%" y="-20%" width="130%" height="150%">'
            '<feDropShadow dx="0" dy="6" stdDeviation="8" flood-color="#000000" flood-opacity="0.10"/>'
            "</filter>"
        )
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            # 2 shadowed elements -> clean
            _write_slide(
                project,
                "01_ok.svg",
                _svg_doc(
                    '<rect data-pptx-role="background" x="0" y="0" width="1280" height="720" fill="#FFFFFF"/>'
                    '<g id="h" data-pptx-bounds="60 40 600 80"><text x="60" y="96" font-size="38" fill="#0F172A">Overview</text></g>'
                    '<rect x="60" y="160" width="500" height="360" rx="16" fill="#FFFFFF" filter="url(#softShadow)"/>'
                    '<rect x="620" y="160" width="500" height="360" rx="16" fill="#FFFFFF" filter="url(#softShadow)"/>',
                    defs=defs,
                ),
            )
            self.assertEqual(slide_lint_main([str(project), "--no-dom"]), 0)

            # 4 shadowed elements -> R-SHADOW-SPAM (exit 2)
            _write_slide(
                project,
                "01_ok.svg",
                _svg_doc(
                    '<rect data-pptx-role="background" x="0" y="0" width="1280" height="720" fill="#FFFFFF"/>'
                    '<g id="h" data-pptx-bounds="60 40 600 80"><text x="60" y="96" font-size="38" fill="#0F172A">Overview</text></g>'
                    '<rect x="60" y="160" width="240" height="240" rx="12" fill="#FFFFFF" filter="url(#softShadow)"/>'
                    '<rect x="340" y="160" width="240" height="240" rx="12" fill="#FFFFFF" filter="url(#softShadow)"/>'
                    '<rect x="620" y="160" width="240" height="240" rx="12" fill="#FFFFFF" filter="url(#softShadow)"/>'
                    '<rect x="900" y="160" width="240" height="240" rx="12" fill="#FFFFFF" filter="url(#softShadow)"/>',
                    defs=defs,
                ),
            )
            self.assertEqual(slide_lint_main([str(project), "--no-dom"]), 2)
            self.assertIn("R-SHADOW-SPAM", [f["rule_id"] for f in _read_report(project)["findings"]])

    def test_eyebrow_pill_deck_rule(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            _write_slide(project, "01_a.svg", _three_card_slide(eyebrow=True))
            _write_slide(project, "02_b.svg", _three_card_slide(eyebrow=True, x_positions=(80, 480, 880)))
            # Use 2 cards on slide 3 to isolate eyebrow pill without triggering card monotony
            _write_slide(
                project,
                "03_c.svg",
                _svg_doc(
                    '<rect data-pptx-role="background" x="0" y="0" width="1280" height="720" fill="#FFFFFF"/>'
                    '<g id="eyebrow" data-pptx-bounds="60 36 160 30">'
                    '<rect x="60" y="36" width="140" height="28" rx="14" fill="#DBEAFE"/>'
                    '<text x="76" y="55" font-size="13" font-weight="bold" fill="#1D4ED8">SECTION</text>'
                    "</g>"
                    '<g id="h" data-pptx-bounds="60 72 800 80"><text x="60" y="122" font-size="38" fill="#0F172A">Takeaway</text></g>'
                    '<g id="body" data-pptx-bounds="60 200 1000 300"><text x="60" y="250" font-size="22" fill="#334155">Single column narrative.</text></g>'
                ),
            )
            self.assertEqual(slide_lint_main([str(project), "--no-dom"]), 2)
            self.assertIn("R-EYEBROW-PILL", [f["rule_id"] for f in _read_report(project)["findings"]])

    def test_breathing_clutter_from_spec_lock(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "spec_lock.md").write_text(
                "<!-- ppt-master-schema: spec-lock/v1 -->\n"
                "# Execution Lock\n\n"
                "## page_rhythm\n"
                "- P01: anchor\n"
                "- P02: breathing\n",
                encoding="utf-8",
            )
            _write_slide(
                project,
                "01_cover.svg",
                _svg_doc(
                    '<rect data-pptx-role="background" x="0" y="0" width="1280" height="720" fill="#0F172A"/>'
                    '<text x="80" y="340" font-size="56" fill="#FFFFFF">Title</text>',
                    role="cover",
                ),
            )
            _write_slide(project, "02_breath.svg", _three_card_slide())
            self.assertEqual(slide_lint_main([str(project), "--no-dom"]), 2)
            self.assertIn("R-BREATHING-CLUTTER", [f["rule_id"] for f in _read_report(project)["findings"]])

    def test_hierarchy_flat_cjk_tracking_and_tight_leading(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            _write_slide(
                project,
                "01_flat.svg",
                _svg_doc(
                    '<rect data-pptx-role="background" x="0" y="0" width="1280" height="720" fill="#FFFFFF"/>'
                    '<text x="60" y="100" font-size="24" font-weight="bold" fill="#0F172A">Flat Heading</text>'
                    '<text x="60" y="180" font-size="20" fill="#334155" letter-spacing="4">中文寬字距測試內容段落</text>'
                    '<text x="60" y="260" font-size="24" fill="#334155">'
                    '<tspan x="60" dy="0">First line</tspan>'
                    '<tspan x="60" dy="20">Tight second line</tspan>'
                    "</text>"
                ),
            )
            rc = slide_lint_main([str(project), "--no-dom"])
            self.assertEqual(rc, 2)
            report = _read_report(project)
            ids = {f["rule_id"] for f in report["findings"]}
            self.assertIn("R-HIERARCHY-FLAT", ids)
            self.assertIn("R-CJK-TRACKING", ids)
            self.assertIn("P-LEADING-TIGHT", ids)
            self.assertGreaterEqual(report["counts"]["finish"], 1)


class OverrideLedgerTests(unittest.TestCase):
    def test_override_validation_and_workflow_log_audit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            _write_slide(project, "01_a.svg", _three_card_slide())
            _write_slide(project, "02_b.svg", _three_card_slide())
            _write_slide(project, "03_c.svg", _three_card_slide())

            # Cannot override Floor rule
            self.assertEqual(
                slide_lint_main([
                    str(project),
                    "--override", "F-CONTRAST",
                    "--pages", "01_a.svg",
                    "--reason", "Attempting to bypass a hard floor rule should fail.",
                ]),
                1,
            )

            # Reject short / trivial reasons
            self.assertEqual(
                slide_lint_main([
                    str(project),
                    "--override", "R-CARD-MONOTONY",
                    "--pages", "01_a.svg,02_b.svg,03_c.svg",
                    "--reason", "ok",
                ]),
                1,
            )
            self.assertEqual(
                slide_lint_main([
                    str(project),
                    "--override", "R-CARD-MONOTONY",
                    "--pages", "01_a.svg,02_b.svg,03_c.svg",
                    "--reason", "by design",
                ]),
                1,
            )

            # First lint fails with exit 2
            self.assertEqual(slide_lint_main([str(project), "--no-dom"]), 2)

            # Valid Reflex override succeeds and logs to workflow.log
            rc_ovr = slide_lint_main([
                str(project),
                "--override", "R-CARD-MONOTONY",
                "--pages", "01_a.svg,02_b.svg,03_c.svg",
                "--reason", "Three consecutive product comparison pages requested by user outline.",
            ])
            self.assertEqual(rc_ovr, 0)
            self.assertTrue((project / "validation" / "reflex_overrides.json").is_file())
            log_text = (project / "validation" / "workflow.log").read_text(encoding="utf-8")
            self.assertIn("SLIDE_LINT_OVERRIDE", log_text)
            self.assertIn("R-CARD-MONOTONY", log_text)

            # Re-running lint now exits 0 with reflex_overridden == 1
            self.assertEqual(slide_lint_main([str(project), "--no-dom"]), 0)
            report = _read_report(project)
            self.assertEqual(report["counts"]["reflex_unresolved"], 0)
            self.assertEqual(report["counts"]["reflex_overridden"], 1)


@unittest.skipUnless(HAS_PLAYWRIGHT, "Playwright is required for Layer B DOM+PNG tests")
class LayerBDomAndPngTests(unittest.TestCase):
    def test_clean_four_slide_deck_cli_subprocess(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "spec_lock.md").write_text(
                "<!-- ppt-master-schema: spec-lock/v1 -->\n"
                "# Execution Lock\n\n"
                "## page_rhythm\n"
                "- P01: anchor\n"
                "- P02: breathing\n"
                "- P03: dense\n"
                "- P04: dense\n",
                encoding="utf-8",
            )
            images_dir = project / "images"
            images_dir.mkdir(parents=True, exist_ok=True)
            # Create a crisp 800x600 solid navy-blue photo asset
            Image.new("RGB", (800, 600), (30, 58, 138)).save(images_dir / "hero.png")

            # Create a local icon under icons/tabler-outline/rocket.svg
            icon_dir = project / "icons" / "tabler-outline"
            icon_dir.mkdir(parents=True, exist_ok=True)
            (icon_dir / "rocket.svg").write_text(
                '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" '
                'fill="none" stroke="currentColor" stroke-width="2">'
                '<path d="M4 20l5 -5"/><path d="M12 4l8 8l-6 6l-8 -8z"/></svg>',
                encoding="utf-8",
            )

            # Slide 1: Cover
            _write_slide(
                project,
                "01_cover.svg",
                _svg_doc(
                    '<rect id="bg" data-pptx-role="background" x="0" y="0" width="1280" height="720" fill="#0F172A"/>'
                    '<g id="hero" data-pptx-bounds="96 220 1040 240">'
                    '<text x="96" y="300" font-size="56" font-weight="bold" fill="#FFFFFF">Design Quality Gate</text>'
                    '<text x="96" y="370" font-size="24" fill="#CBD5E1">Deterministic verification for native presentations</text>'
                    "</g>",
                    role="cover",
                ),
            )

            # Slide 2: Breathing Hero Quote
            _write_slide(
                project,
                "02_quote.svg",
                _svg_doc(
                    '<rect id="bg" data-pptx-role="background" x="0" y="0" width="1280" height="720" fill="#F8FAFC"/>'
                    '<g id="quote-box" data-pptx-bounds="120 180 1040 320">'
                    '<line x1="120" y1="200" x2="220" y2="200" stroke="#2563EB" stroke-width="4"/>'
                    '<text x="120" y="290" font-size="44" font-weight="bold" fill="#0F172A">Clarity emerges from discipline.</text>'
                    '<text x="120" y="365" font-size="20" fill="#475569">Presentation Architecture Principle</text>'
                    "</g>",
                ),
            )

            # Slide 3: Asymmetric Split with Photo + Dark Scrim + Inline Icon
            _write_slide(
                project,
                "03_split.svg",
                _svg_doc(
                    '<rect id="bg" data-pptx-role="background" x="0" y="0" width="1280" height="720" fill="#0F172A"/>'
                    '<g id="media" data-pptx-bounds="0 0 760 720">'
                    '<image href="../images/hero.png" x="0" y="0" width="760" height="720" preserveAspectRatio="xMidYMid slice"/>'
                    '<rect x="0" y="0" width="760" height="720" fill="#0F172A" fill-opacity="0.72"/>'
                    '<text x="72" y="320" font-size="40" font-weight="bold" fill="#FFFFFF">Visual Grounding</text>'
                    '<text x="72" y="385" font-size="20" fill="#E2E8F0">Scrimmed overlay keeps text legible.</text>'
                    "</g>"
                    '<g id="takeaway" data-pptx-bounds="800 180 420 420">'
                    '<use data-icon="tabler-outline/rocket" x="820" y="200" width="48" height="48" fill="#38BDF8"/>'
                    '<text x="820" y="300" font-size="26" font-weight="bold" fill="#FFFFFF">Key Result</text>'
                    '<text x="820" y="360" font-size="18" fill="#CBD5E1">Zero-token DOM checks run locally.</text>'
                    "</g>",
                ),
            )

            # Slide 4: 2-Column Layout with generous height & clean alignment
            _write_slide(
                project,
                "04_compare.svg",
                _svg_doc(
                    '<rect id="bg" data-pptx-role="background" x="0" y="0" width="1280" height="720" fill="#FFFFFF"/>'
                    '<g id="hdr" data-pptx-bounds="64 48 900 84">'
                    '<text x="64" y="106" font-size="38" font-weight="bold" fill="#0F172A">Two-Tier Architecture</text>'
                    "</g>"
                    '<g id="col-left" data-pptx-bounds="64 176 550 440">'
                    '<rect x="64" y="176" width="550" height="440" rx="16" fill="#F1F5F9"/>'
                    '<text x="96" y="240" font-size="26" font-weight="bold" fill="#0F172A">Layer A: AST</text>'
                    '<text x="96" y="300" font-size="18" fill="#334155">Pure XML structural checks across all slides.</text>'
                    "</g>"
                    '<g id="col-right" data-pptx-bounds="664 176 550 440">'
                    '<rect x="664" y="176" width="550" height="440" rx="16" fill="#F1F5F9"/>'
                    '<text x="696" y="240" font-size="26" font-weight="bold" fill="#0F172A">Layer B: Chromium</text>'
                    '<text x="696" y="300" font-size="18" fill="#334155">True bounding boxes and pixel contrast.</text>'
                    "</g>",
                ),
            )

            proc = subprocess.run(
                [sys.executable, str(SLIDE_LINT_SCRIPT), str(project)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stdout + "\n" + proc.stderr)
            report = _read_report(project)
            self.assertTrue(report["dom_enabled"])
            self.assertEqual(report["counts"]["floor"], 0)
            self.assertEqual(report["counts"]["reflex_unresolved"], 0)
            self.assertEqual(report["counts"]["finish"], 0)

    def test_floor_oob_overlap_overflow_contrast_broken_img_and_blank(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            images_dir = project / "images"
            images_dir.mkdir(parents=True, exist_ok=True)
            # High-contrast checkerboard image to trigger F-BUSY-BG / F-CONTRAST
            checker = Image.new("RGB", (320, 120), (255, 255, 255))
            for y in range(0, 120, 10):
                for x in range(0, 320, 10):
                    if ((x // 10) + (y // 10)) % 2 == 0:
                        for dy in range(10):
                            for dx in range(10):
                                checker.putpixel((x + dx, y + dy), (15, 23, 42))
            checker.save(images_dir / "checker.png")

            # Slide 1: F-OOB + F-TEXT-OVERLAP + F-TEXT-OVERFLOW + F-CONTRAST + F-IMG-BROKEN
            _write_slide(
                project,
                "01_floor_hits.svg",
                _svg_doc(
                    '<rect id="bg" data-pptx-role="background" x="0" y="0" width="1280" height="720" fill="#FFFFFF"/>'
                    '<g id="oob-box" data-pptx-bounds="1180 60 150 80">'
                    '<rect id="oob-rect" x="1210" y="60" width="140" height="80" fill="#1E293B"/>'
                    "</g>"
                    '<g id="overlap-box" data-pptx-bounds="60 160 500 120">'
                    '<text id="t1" x="60" y="210" font-size="32" fill="#0F172A">Overlapping First Line</text>'
                    '<text id="t2" x="60" y="212" font-size="32" fill="#0F172A">Overlapping Second Line</text>'
                    "</g>"
                    '<g id="overflow-box" data-pptx-bounds="60 300 140 60">'
                    '<text id="t-overflow" x="64" y="340" font-size="22" fill="#0F172A">'
                    "This sentence is intentionally way too long for a 140px box"
                    "</text>"
                    "</g>"
                    '<g id="low-contrast-box" data-pptx-bounds="60 400 500 80">'
                    '<text id="t-faint" x="60" y="450" font-size="20" fill="#B0B5BD">Faint unreadable gray text</text>'
                    "</g>"
                    '<image id="missing-img" href="../images/does_not_exist.png" x="700" y="200" width="300" height="200"/>'
                    '<image id="busy-img" href="../images/checker.png" x="60" y="510" width="320" height="120"/>'
                    '<text id="t-busy" x="80" y="575" font-size="28" font-weight="bold" fill="#64748B">No Scrim Text</text>'
                ),
            )

            # Slide 2: F-BLANK
            _write_slide(
                project,
                "02_blank.svg",
                _svg_doc('<rect x="0" y="0" width="1280" height="720" fill="#FFFFFF"/>'),
            )

            rc = slide_lint_main([str(project), "--quick-generate"])
            self.assertEqual(rc, 1)
            report = _read_report(project)
            found_ids = {f["rule_id"] for f in report["findings"]}
            self.assertIn("F-OOB", found_ids)
            self.assertIn("F-TEXT-OVERLAP", found_ids)
            self.assertIn("F-TEXT-OVERFLOW", found_ids)
            self.assertIn("F-CONTRAST", found_ids)
            self.assertIn("F-IMG-BROKEN", found_ids)
            self.assertIn("F-BLANK", found_ids)

    def test_busy_bg_rule_distinct_from_contrast(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            images_dir = project / "images"
            images_dir.mkdir(parents=True, exist_ok=True)
            # 60% white / 40% dark-slate stripes so median bg is white (#FFFFFF),
            # giving #64748B large bold text ~4.76:1 (>= 3.0, < 6.0) with high lum_stdev -> F-BUSY-BG.
            checker = Image.new("RGB", (400, 120), (255, 255, 255))
            for y in range(120):
                for x in range(400):
                    if (x % 20) < 8:
                        checker.putpixel((x, y), (15, 23, 42))
            checker.save(images_dir / "checker.png")

            _write_slide(
                project,
                "01_busy.svg",
                _svg_doc(
                    '<rect data-pptx-role="background" x="0" y="0" width="1280" height="720" fill="#FFFFFF"/>'
                    '<text x="80" y="100" font-size="38" font-weight="bold" fill="#0F172A">Photo Overlay</text>'
                    '<image href="../images/checker.png" x="80" y="180" width="400" height="120"/>'
                    '<text id="t-busy" x="110" y="250" font-size="32" font-weight="bold" fill="#64748B">Busy Photo</text>'
                ),
            )
            rc = slide_lint_main([str(project), "--quick-generate"])
            self.assertEqual(rc, 1)
            found_ids = {f["rule_id"] for f in _read_report(project)["findings"]}
            self.assertIn("F-BUSY-BG", found_ids)

    def test_finish_align_drift_and_grid_gutter(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            _write_slide(
                project,
                "01_drift.svg",
                _three_card_slide(
                    y_offsets=(180, 184, 180),
                    x_positions=(60, 460, 890),
                ),
            )
            rc = slide_lint_main([str(project), "--quick-generate"])
            self.assertEqual(rc, 0)
            found_ids = {f["rule_id"] for f in _read_report(project)["findings"]}
            self.assertIn("P-ALIGN-DRIFT", found_ids)
            self.assertIn("P-GRID-GUTTER", found_ids)

    def test_density_flatline_across_eight_content_slides(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            for idx in range(1, 9):
                # Alternate between 2-col and 3-col so R-CARD-MONOTONY does not fire,
                # while keeping total covered area tightly identical (~58% coverage).
                if idx % 2 == 1:
                    body = (
                        '<rect data-pptx-role="background" x="0" y="0" width="1280" height="720" fill="#FFFFFF"/>'
                        '<text x="60" y="100" font-size="38" font-weight="bold" fill="#0F172A">Slide Title</text>'
                        '<rect x="60" y="160" width="560" height="440" rx="12" fill="#F1F5F9"/>'
                        '<rect x="660" y="160" width="560" height="440" rx="12" fill="#F1F5F9"/>'
                        '<text x="90" y="240" font-size="20" fill="#334155">Left column details.</text>'
                        '<text x="690" y="240" font-size="20" fill="#334155">Right column details.</text>'
                    )
                else:
                    body = (
                        '<rect data-pptx-role="background" x="0" y="0" width="1280" height="720" fill="#FFFFFF"/>'
                        '<text x="60" y="100" font-size="38" font-weight="bold" fill="#0F172A">Slide Title</text>'
                        '<rect x="60" y="160" width="360" height="440" rx="12" fill="#F1F5F9"/>'
                        '<rect x="460" y="160" width="360" height="440" rx="12" fill="#F1F5F9"/>'
                        '<rect x="860" y="160" width="360" height="440" rx="12" fill="#F1F5F9"/>'
                        '<text x="90" y="240" font-size="20" fill="#334155">Point 1</text>'
                        '<text x="490" y="240" font-size="20" fill="#334155">Point 2</text>'
                        '<text x="890" y="240" font-size="20" fill="#334155">Point 3</text>'
                    )
                _write_slide(project, f"{idx:02d}_content.svg", _svg_doc(body))

            rc = slide_lint_main([str(project), "--quick-generate"])
            self.assertEqual(rc, 2)
            found_ids = {f["rule_id"] for f in _read_report(project)["findings"]}
            self.assertIn("R-DENSITY-FLATLINE", found_ids)


if __name__ == "__main__":
    unittest.main()
