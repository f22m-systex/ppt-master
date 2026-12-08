#!/usr/bin/env python3
"""
PPT Master - Layer B Chromium DOM & PNG Render Lint

Renders slide SVGs in headless Chromium (either via an active live-preview
server or serverless via Playwright route interception + inline icon
expansion), executes dom_probe.js, and evaluates Floor / Reflex / Finish rules
using true rendered bounding boxes and WCAG 2.1 pixel contrast sampling.

Usage:
    Imported by slide_lint.cli.

Examples:
    dom_result = run_dom_lint(project_path, svg_paths, ast_contexts)

Dependencies:
    playwright, Pillow (gracefully skips Layer B when unavailable)
"""

from __future__ import annotations

import html
import io
import json
import math
import mimetypes
import re
import statistics
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

_SCRIPTS_DIR = Path(__file__).resolve().parents[1]
_FINALIZE_DIR = _SCRIPTS_DIR / "svg_finalize"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))
if str(_FINALIZE_DIR) not in sys.path:
    sys.path.insert(0, str(_FINALIZE_DIR))

from embed_icons import (  # noqa: E402
    collect_svg_ids,
    extract_paths_from_icon,
    generate_icon_group,
    parse_use_element,
    resolve_icon_color,
    resolve_icon_path,
)
from resource_paths import icon_dir_for_project  # noqa: E402
from server_common import lock_pid, process_alive, read_lock  # noqa: E402
from svg_to_pptx.canvas_contract import CanvasContractError, parse_project_svg_root  # noqa: E402

from .ast_slop import PageAstContext  # noqa: E402
from .rules import Finding  # noqa: E402

_PROBE_JS_PATH = Path(__file__).resolve().parent / "dom_probe.js"
_USE_ICON_RE = re.compile(r'<use\b(?=[^>]*\bdata-icon\s*=)[^>]*(?:/>|>\s*</use>)', re.IGNORECASE | re.DOTALL)
_ALL_BG_THRESHOLD = 0.99
_STRUCTURAL_ROLES = frozenset({"cover", "toc", "section", "ending"})
_LOCAL_HOST_BASE = "http://ppt-master.local"


@dataclass
class DomLintResult:
    """Result container for Layer B DOM + PNG inspection."""

    available: bool
    skip_reason: str | None = None
    findings: list[Finding] = field(default_factory=list)
    page_metrics: dict[str, dict[str, Any]] = field(default_factory=dict)


def _discover_live_server_url(project_path: Path) -> str | None:
    """Return a healthy live-preview server URL for project_path if running."""
    lock_paths = (
        project_path / "live_preview" / "lock.json",
        project_path / ".live_preview.lock",
    )
    for lock_path in lock_paths:
        lock = read_lock(lock_path)
        if not lock or not process_alive(lock_pid(lock)):
            continue
        try:
            port = int(lock.get("port", 0) or 0)
        except (TypeError, ValueError):
            port = 0
        if not (1 <= port <= 65535):
            continue
        url = f"http://127.0.0.1:{port}"
        try:
            with urllib.request.urlopen(f"{url}/api/health", timeout=1.5) as resp:
                if resp.status == 200:
                    data = json.load(resp)
                    if isinstance(data, dict) and data.get("project") == str(project_path.resolve()):
                        return url
        except (urllib.error.URLError, OSError, ValueError):
            continue
    return None


def _fetch_slide_from_server(server_url: str, page_name: str) -> str:
    """Fetch inlined SVG content from an active live-preview server."""
    url = f"{server_url.rstrip('/')}/api/slide/{urllib.parse.quote(page_name)}"
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=5.0) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    content = payload.get("content") if isinstance(payload, dict) else None
    if not isinstance(content, str):
        raise RuntimeError(f"Unexpected response from {url}")
    return content


def _inline_icons_serverless(svg_content: str, project_path: Path) -> str:
    """Inline <use data-icon='...'/> placeholders directly from <project>/icons/."""
    matches = list(_USE_ICON_RE.finditer(svg_content))
    if not matches:
        return svg_content

    icons_dir = icon_dir_for_project(project_path)
    svg_output_dir = project_path / "svg_output"
    used_ids = collect_svg_ids(svg_content)
    updated = svg_content

    for match in reversed(matches):
        use_str = match.group(0)
        try:
            attrs = parse_use_element(use_str)
            icon_name = str(attrs.get("icon") or "").strip()
            if not icon_name:
                continue
            icon_path, _ = resolve_icon_path(icon_name, icons_dir)
            if not icon_path.is_file():
                continue
            elements, style, base_size = extract_paths_from_icon(
                icon_path,
                target_dir=svg_output_dir,
            )
            if not elements:
                continue
            resolve_icon_color(attrs, style)
            replacement = generate_icon_group(attrs, elements, style, base_size, used_ids=used_ids)
        except Exception:  # noqa: BLE001 — keep unresolvable placeholders intact
            continue
        updated = updated[:match.start()] + replacement + updated[match.end():]
    return updated


def _parse_canvas_dims(svg_content: str, page_name: str) -> tuple[float, float, int, int]:
    """Return (vb_w, vb_h, png_w, png_h) from SVG root viewBox."""
    root = ET.fromstring(svg_content)
    vb = parse_project_svg_root(root, context=page_name)
    w, h = vb.pixel_dimensions
    return w, h, max(1, math.ceil(w)), max(1, math.ceil(h))


def _relative_luminance(rgb: tuple[float, float, float]) -> float:
    """Compute WCAG 2.1 relative luminance from 8-bit RGB values."""
    channels: list[float] = []
    for ch in rgb:
        srgb = max(0.0, min(1.0, ch / 255.0))
        if srgb <= 0.03928:
            channels.append(srgb / 12.92)
        else:
            channels.append(((srgb + 0.055) / 1.055) ** 2.4)
    return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]


def _wcag_contrast(fg_rgb: tuple[float, float, float], bg_rgb: tuple[float, float, float]) -> float:
    """Return WCAG 2.1 contrast ratio >= 1.0."""
    l1 = _relative_luminance(fg_rgb)
    l2 = _relative_luminance(bg_rgb)
    hi = max(l1, l2)
    lo = min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


def _is_all_background_png(img: Any) -> bool:
    """Return True if a single quantized 6-bit color dominates >= 99% of pixels."""
    get_pixels = getattr(img, "get_flattened_data", img.getdata)
    pixels = get_pixels()
    total = img.width * img.height
    if total == 0:
        return True
    counts: dict[tuple[int, int, int], int] = {}
    for r, g, b in pixels:
        key = (r >> 2, g >> 2, b >> 2)
        counts[key] = counts.get(key, 0) + 1
    return max(counts.values()) / total >= _ALL_BG_THRESHOLD


def _sample_text_background(
    img: Any,
    px_box: tuple[int, int, int, int],
    fg_rgb: tuple[int, int, int],
) -> tuple[tuple[float, float, float], float] | None:
    """Sample background pixels around text bbox; return (median_rgb, lum_stdev)."""
    x0, y0, x1, y1 = px_box
    pad = 4
    ox0 = max(0, x0 - pad)
    oy0 = max(0, y0 - pad)
    ox1 = min(img.width, x1 + pad)
    oy1 = min(img.height, y1 + pad)
    if ox1 <= ox0 or oy1 <= oy0:
        return None

    samples: list[tuple[int, int, int]] = []
    # Top and bottom strips outside text box
    for y in range(oy0, oy1):
        in_y = y0 <= y < y1
        for x in range(ox0, ox1):
            if in_y and x0 <= x < x1:
                continue
            samples.append(img.getpixel((x, y)))

    # Fallback: if text touches canvas edges leaving few outer pixels, sample
    # interior pixels clearly distinct from foreground color.
    if len(samples) < 8:
        ix0, iy0 = max(0, x0), max(0, y0)
        ix1, iy1 = min(img.width, x1), min(img.height, y1)
        for y in range(iy0, iy1):
            for x in range(ix0, ix1):
                px = img.getpixel((x, y))
                dist_sq = (px[0] - fg_rgb[0]) ** 2 + (px[1] - fg_rgb[1]) ** 2 + (px[2] - fg_rgb[2]) ** 2
                if dist_sq > 45 * 45:
                    samples.append(px)

    if len(samples) < 8:
        return None

    med_r = statistics.median(p[0] for p in samples)
    med_g = statistics.median(p[1] for p in samples)
    med_b = statistics.median(p[2] for p in samples)
    lums = [_relative_luminance(p) for p in samples]
    lum_std = statistics.pstdev(lums) if len(lums) >= 2 else 0.0
    return (med_r, med_g, med_b), lum_std


def _rect_intersection(a: dict[str, float], b: dict[str, float]) -> tuple[float, float, float]:
    """Return (overlap_w, overlap_h, overlap_area) between two {x, y, w, h} rects."""
    ix0 = max(a["x"], b["x"])
    iy0 = max(a["y"], b["y"])
    ix1 = min(a["x"] + a["w"], b["x"] + b["w"])
    iy1 = min(a["y"] + a["h"], b["y"] + b["h"])
    ow = max(0.0, ix1 - ix0)
    oh = max(0.0, iy1 - iy0)
    return ow, oh, ow * oh


def _evaluate_page_dom(
    page_name: str,
    probe: dict[str, Any],
    png_bytes: bytes,
    ast_ctx: PageAstContext | None,
    pil_image_cls: Any,
) -> tuple[list[Finding], dict[str, Any]]:
    """Evaluate all Layer B single-page rules against DOM probe + PNG."""
    findings: list[Finding] = []
    vb = probe["viewBox"]
    vb_w = float(vb["width"])
    vb_h = float(vb["height"])

    img = pil_image_cls.open(io.BytesIO(png_bytes)).convert("RGB")

    # 1. F-BLANK
    if _is_all_background_png(img):
        findings.append(
            Finding(
                rule_id="F-BLANK",
                tier="floor",
                pages=[page_name],
                element="slide",
                message="Rendered PNG is >= 99% single background color (blank or broken slide).",
                evidence={"png_size": [img.width, img.height]},
            )
        )

    # 2. F-OOB
    oob_margin = 2.5
    for el in probe.get("elements", []):
        if el.get("morphStaging") or el.get("isFullCanvasRect") or el.get("isFullBleedImage"):
            continue
        if el.get("role") in {"background", "decoration", "watermark"}:
            continue
        if el.get("hasClip") and el.get("tag") != "text":
            continue
        b = el["bbox"]
        if (
            b["x"] < -oob_margin
            or b["y"] < -oob_margin
            or b["x"] + b["w"] > vb_w + oob_margin
            or b["y"] + b["h"] > vb_h + oob_margin
        ):
            findings.append(
                Finding(
                    rule_id="F-OOB",
                    tier="floor",
                    pages=[page_name],
                    element=str(el["id"]),
                    message=(
                        f"Element extends outside canvas viewBox ({vb_w:.0f}x{vb_h:.0f}): "
                        f"bbox=({b['x']:.1f}, {b['y']:.1f}, {b['w']:.1f}, {b['h']:.1f})."
                    ),
                    evidence={"bbox": b, "viewBox": [vb_w, vb_h]},
                )
            )

    # 3. F-TEXT-OVERLAP
    visible_texts = [t for t in probe.get("texts", []) if not t.get("isDecorative")]
    for i in range(len(visible_texts)):
        ta = visible_texts[i]
        ba = ta["bbox"]
        area_a = max(ba["w"] * ba["h"], 1.0)
        for j in range(i + 1, len(visible_texts)):
            tb = visible_texts[j]
            bb = tb["bbox"]
            area_b = max(bb["w"] * bb["h"], 1.0)
            ow, oh, oarea = _rect_intersection(ba, bb)
            if ow > 4.0 and oh > 4.0 and (oarea / min(area_a, area_b)) > 0.05:
                findings.append(
                    Finding(
                        rule_id="F-TEXT-OVERLAP",
                        tier="floor",
                        pages=[page_name],
                        element=f"{ta['id']} vs {tb['id']}",
                        message=(
                            f"Rendered <text> elements overlap ({ow:.1f}x{oh:.1f}px): "
                            f"{ta['text']!r} and {tb['text']!r}."
                        ),
                        evidence={
                            "a": ta["id"],
                            "b": tb["id"],
                            "overlap": [round(ow, 1), round(oh, 1)],
                        },
                    )
                )

    # 4. F-TEXT-OVERFLOW (against data-pptx-bounds and enclosing card <rect>)
    cards = probe.get("cards", [])
    overflow_margin = 4.0
    for txt in visible_texts:
        tb = txt["bbox"]
        bounds = txt.get("boundsRect")
        overflowed = False
        if bounds:
            if (
                tb["x"] < bounds["x"] - overflow_margin
                or tb["y"] < bounds["y"] - overflow_margin
                or tb["x"] + tb["w"] > bounds["x"] + bounds["w"] + overflow_margin
                or tb["y"] + tb["h"] > bounds["y"] + bounds["h"] + overflow_margin
            ):
                overflowed = True
                findings.append(
                    Finding(
                        rule_id="F-TEXT-OVERFLOW",
                        tier="floor",
                        pages=[page_name],
                        element=str(txt["id"]),
                        message=(
                            f"Rendered text {txt['text']!r} overflows its group bounds "
                            f"({bounds['x']:.0f},{bounds['y']:.0f},{bounds['w']:.0f},{bounds['h']:.0f})."
                        ),
                        evidence={"text_bbox": tb, "bounds": bounds},
                    )
                )
        if not overflowed and cards:
            cx = tb["x"] + tb["w"] / 2.0
            cy = tb["y"] + tb["h"] / 2.0
            # Check enclosing card containing text center (or top-left anchor)
            for card in cards:
                cb = card["bbox"]
                if (
                    cb["x"] <= cx <= cb["x"] + cb["w"]
                    and cb["y"] <= cy <= cb["y"] + cb["h"]
                ) or (
                    cb["x"] <= tb["x"] + 6.0 <= cb["x"] + cb["w"]
                    and cb["y"] <= tb["y"] + 6.0 <= cb["y"] + cb["h"]
                ):
                    if (
                        tb["x"] < cb["x"] - overflow_margin
                        or tb["y"] < cb["y"] - overflow_margin
                        or tb["x"] + tb["w"] > cb["x"] + cb["w"] + overflow_margin
                        or tb["y"] + tb["h"] > cb["y"] + cb["h"] + overflow_margin
                    ):
                        findings.append(
                            Finding(
                                rule_id="F-TEXT-OVERFLOW",
                                tier="floor",
                                pages=[page_name],
                                element=str(txt["id"]),
                                message=(
                                    f"Rendered text {txt['text']!r} overflows card {card['id']}."
                                ),
                                evidence={"text_bbox": tb, "card_bbox": cb, "card": card["id"]},
                            )
                        )
                        break

    # 5. F-CONTRAST & F-BUSY-BG
    scale_x = img.width / max(vb_w, 1.0)
    scale_y = img.height / max(vb_h, 1.0)
    for txt in visible_texts:
        fill_rgb = txt.get("fillRgb")
        if not fill_rgb or len(fill_rgb) != 3:
            continue
        opacity = float(txt.get("opacity", 1.0))
        fs = float(txt.get("fontSize", 16.0))
        fw = float(txt.get("fontWeight", 400.0))
        tb = txt["bbox"]
        if opacity < 0.35 or fs < 9.0 or tb["w"] < 4.0 or tb["h"] < 6.0:
            continue

        px0 = int(math.floor(tb["x"] * scale_x))
        py0 = int(math.floor(tb["y"] * scale_y))
        px1 = int(math.ceil((tb["x"] + tb["w"]) * scale_x))
        py1 = int(math.ceil((tb["y"] + tb["h"]) * scale_y))

        sampled = _sample_text_background(
            img,
            (px0, py0, px1, py1),
            (int(fill_rgb[0]), int(fill_rgb[1]), int(fill_rgb[2])),
        )
        if sampled is None:
            continue
        bg_rgb, lum_std = sampled
        # Blend foreground opacity against sampled background
        eff_fg = tuple(
            opacity * float(fill_rgb[c]) + (1.0 - opacity) * bg_rgb[c]
            for c in range(3)
        )
        contrast = _wcag_contrast(eff_fg, bg_rgb)
        is_large = fs >= 24.0 or (fw >= 600.0 and fs >= 18.66)
        min_ratio = 3.0 if is_large else 4.5

        if contrast < min_ratio:
            findings.append(
                Finding(
                    rule_id="F-CONTRAST",
                    tier="floor",
                    pages=[page_name],
                    element=str(txt["id"]),
                    message=(
                        f"Low contrast {contrast:.2f}:1 (< {min_ratio:.1f}:1) for "
                        f"{txt['text']!r} (fg={fill_rgb}, sampled_bg={[round(x) for x in bg_rgb]})."
                    ),
                    evidence={
                        "contrast": round(contrast, 2),
                        "required": min_ratio,
                        "fg_rgb": fill_rgb,
                        "bg_rgb": [round(x, 1) for x in bg_rgb],
                        "font_size": round(fs, 1),
                    },
                )
            )
        elif contrast < 6.0 and lum_std > 0.22:
            findings.append(
                Finding(
                    rule_id="F-BUSY-BG",
                    tier="floor",
                    pages=[page_name],
                    element=str(txt["id"]),
                    message=(
                        f"Text {txt['text']!r} over noisy background without scrim "
                        f"(lum_stdev={lum_std:.2f}, contrast={contrast:.2f}:1)."
                    ),
                    evidence={
                        "contrast": round(contrast, 2),
                        "lum_stdev": round(lum_std, 3),
                    },
                )
            )

    # 6. F-IMG-BROKEN
    for im in probe.get("images", []):
        nw = int(im.get("naturalWidth") or 0)
        nh = int(im.get("naturalHeight") or 0)
        if not im.get("loadOk") or nw <= 0 or nh <= 0:
            findings.append(
                Finding(
                    rule_id="F-IMG-BROKEN",
                    tier="floor",
                    pages=[page_name],
                    element=str(im["id"]),
                    message=f"Image failed to load: href={im.get('href')!r}.",
                    evidence={"href": im.get("href"), "naturalWidth": nw, "naturalHeight": nh},
                )
            )
            continue
        par = str(im.get("preserveAspectRatio") or "")
        ib = im["bbox"]
        if par == "none" and ib["w"] > 0 and ib["h"] > 0:
            nat_ratio = nw / nh
            ren_ratio = ib["w"] / ib["h"]
            distortion = max(nat_ratio / ren_ratio, ren_ratio / nat_ratio)
            if distortion > 1.25:
                findings.append(
                    Finding(
                        rule_id="F-IMG-BROKEN",
                        tier="floor",
                        pages=[page_name],
                        element=str(im["id"]),
                        message=(
                            f"Image aspect ratio distorted {distortion:.2f}x (> 1.25x) "
                            f"with preserveAspectRatio='none'."
                        ),
                        evidence={
                            "href": im.get("href"),
                            "distortion": round(distortion, 2),
                            "natural": [nw, nh],
                            "rendered": [round(ib["w"], 1), round(ib["h"], 1)],
                        },
                    )
                )

    # 7. P-ALIGN-DRIFT (cards first, or root content groups)
    align_candidates = cards if len(cards) >= 2 else probe.get("rootGroups", [])
    reported_align: set[tuple[str, str]] = set()
    for i in range(len(align_candidates)):
        a = align_candidates[i]
        ab = a["bbox"]
        for j in range(i + 1, len(align_candidates)):
            b = align_candidates[j]
            bb = b["bbox"]
            dx = abs(ab["x"] - bb["x"])
            dy = abs(ab["y"] - bb["y"])
            # Same-column alignment drift (separated vertically)
            if 1.5 < dx <= 6.0 and abs(ab["y"] - bb["y"]) > min(ab["h"], bb["h"]) * 0.5:
                key = ("x", a["id"], b["id"])
                if key not in reported_align:
                    reported_align.add(key)
                    findings.append(
                        Finding(
                            rule_id="P-ALIGN-DRIFT",
                            tier="finish",
                            pages=[page_name],
                            element=f"{a['id']} vs {b['id']}",
                            message=f"Column x-alignment drift of {dx:.1f}px ({ab['x']:.1f} vs {bb['x']:.1f}).",
                            evidence={"axis": "x", "delta": round(dx, 2)},
                        )
                    )
            # Same-row alignment drift (separated horizontally)
            if 1.5 < dy <= 6.0 and abs(ab["x"] - bb["x"]) > min(ab["w"], bb["w"]) * 0.5:
                key = ("y", a["id"], b["id"])
                if key not in reported_align:
                    reported_align.add(key)
                    findings.append(
                        Finding(
                            rule_id="P-ALIGN-DRIFT",
                            tier="finish",
                            pages=[page_name],
                            element=f"{a['id']} vs {b['id']}",
                            message=f"Row y-alignment drift of {dy:.1f}px ({ab['y']:.1f} vs {bb['y']:.1f}).",
                            evidence={"axis": "y", "delta": round(dy, 2)},
                        )
                    )

    # 8. P-GRID-GUTTER (horizontal rows of >= 3 peer cards)
    if len(cards) >= 3:
        rows_by_y: list[list[dict[str, Any]]] = []
        for card in sorted(cards, key=lambda c: c["bbox"]["y"]):
            cy = card["bbox"]["y"] + card["bbox"]["h"] / 2.0
            placed = False
            for row in rows_by_y:
                ry = row[0]["bbox"]["y"] + row[0]["bbox"]["h"] / 2.0
                if abs(cy - ry) <= 30.0:
                    row.append(card)
                    placed = True
                    break
            if not placed:
                rows_by_y.append([card])

        for row in rows_by_y:
            if len(row) < 3:
                continue
            row.sort(key=lambda c: c["bbox"]["x"])
            gaps = [
                row[k + 1]["bbox"]["x"] - (row[k]["bbox"]["x"] + row[k]["bbox"]["w"])
                for k in range(len(row) - 1)
            ]
            if all(g >= 0 for g in gaps):
                avg_gap = sum(gaps) / len(gaps)
                spread = max(gaps) - min(gaps)
                if spread > max(4.0, 0.08 * max(avg_gap, 1.0)):
                    findings.append(
                        Finding(
                            rule_id="P-GRID-GUTTER",
                            tier="finish",
                            pages=[page_name],
                            element=row[0]["id"],
                            message=(
                                f"Uneven horizontal card gutters {[round(g, 1) for g in gaps]} "
                                f"(spread={spread:.1f}px)."
                            ),
                            evidence={"gaps": [round(g, 1) for g in gaps], "spread": round(spread, 1)},
                        )
                    )

    # 9. P-VOID-IMBALANCE (dense content slide packed in upper < 45% height)
    rhythm = ast_ctx.rhythm if ast_ctx else "dense"
    role = ast_ctx.page_role if ast_ctx else "content"
    hull = probe.get("contentHull")
    if role not in _STRUCTURAL_ROLES and rhythm == "dense" and hull:
        hull_h = float(hull["maxY"]) - float(hull["minY"])
        bottom_void = vb_h - float(hull["maxY"])
        if hull_h < 0.45 * vb_h and bottom_void > 0.40 * vb_h:
            findings.append(
                Finding(
                    rule_id="P-VOID-IMBALANCE",
                    tier="finish",
                    pages=[page_name],
                    element="slide",
                    message=(
                        f"Dense slide packs content into {hull_h / vb_h:.0%} height, "
                        f"leaving {bottom_void / vb_h:.0%} empty space at the bottom."
                    ),
                    evidence={
                        "hull_height_ratio": round(hull_h / vb_h, 3),
                        "bottom_void_ratio": round(bottom_void / vb_h, 3),
                    },
                )
            )

    metrics = {
        "coverage": round(float(probe.get("coverage", 0.0)), 4),
        "content_hull": hull,
        "text_count": len(visible_texts),
        "image_count": len(probe.get("images", [])),
    }
    return findings, metrics


def run_dom_lint(
    project_path: Path,
    svg_paths: list[Path],
    ast_contexts: dict[str, PageAstContext],
    *,
    server_url: str | None = None,
    save_png: bool = False,
) -> DomLintResult:
    """Run Chromium DOM + PNG checks across svg_paths; degrade gracefully if deps missing."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return DomLintResult(available=False, skip_reason="playwright is not installed")

    try:
        from PIL import Image as PILImage
    except ImportError:
        return DomLintResult(available=False, skip_reason="Pillow (PIL) is not installed")

    probe_js = _PROBE_JS_PATH.read_text(encoding="utf-8")
    resolved_project = project_path.resolve()
    active_server = server_url or _discover_live_server_url(resolved_project)
    preview_dir = resolved_project / ".preview"
    if save_png:
        preview_dir.mkdir(parents=True, exist_ok=True)

    findings: list[Finding] = []
    page_metrics: dict[str, dict[str, Any]] = {}

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            try:
                context = browser.new_context()

                if not active_server:
                    def _handle_local_route(route: Any) -> None:
                        parsed = urllib.parse.urlsplit(route.request.url)
                        rel_path = urllib.parse.unquote(parsed.path).lstrip("/")
                        if rel_path == "svg_output/__host__.html":
                            route.fulfill(
                                status=200,
                                content_type="text/html; charset=utf-8",
                                body=(
                                    "<!doctype html><html><head>"
                                    f"<base href=\"{_LOCAL_HOST_BASE}/svg_output/\">"
                                    "</head><body></body></html>"
                                ),
                            )
                            return

                        target = (resolved_project / rel_path).resolve()
                        try:
                            is_inside = target.is_relative_to(resolved_project)
                        except AttributeError:
                            is_inside = str(target).startswith(str(resolved_project))
                        if not is_inside or not target.is_file():
                            route.fulfill(status=404, content_type="text/plain", body="Not Found")
                            return

                        mime, _ = mimetypes.guess_type(str(target))
                        route.fulfill(
                            status=200,
                            content_type=mime or "application/octet-stream",
                            body=target.read_bytes(),
                        )

                    context.route(f"{_LOCAL_HOST_BASE}/**", _handle_local_route)

                for svg_path in svg_paths:
                    page_name = svg_path.name
                    ast_ctx = ast_contexts.get(page_name)
                    if ast_ctx and ast_ctx.parse_error:
                        continue

                    if active_server:
                        svg_content = _fetch_slide_from_server(active_server, page_name)
                        base_url = active_server
                    else:
                        raw_svg = svg_path.read_text(encoding="utf-8")
                        svg_content = _inline_icons_serverless(raw_svg, resolved_project)
                        base_url = f"{_LOCAL_HOST_BASE}/svg_output/__host__.html"

                    try:
                        vb_w, vb_h, png_w, png_h = _parse_canvas_dims(svg_content, page_name)
                    except (ET.ParseError, CanvasContractError):
                        continue

                    pg = context.new_page()
                    try:
                        pg.set_viewport_size({"width": png_w, "height": png_h})
                        pg.goto(base_url, wait_until="domcontentloaded")
                        probe = pg.evaluate(
                            probe_js,
                            {"svgContent": svg_content, "width": vb_w, "height": vb_h},
                        )
                        if isinstance(probe, dict) and probe.get("error"):
                            continue
                        png_bytes = pg.screenshot(type="png", full_page=False)
                        if save_png:
                            stem = page_name[:-4] if page_name.endswith(".svg") else page_name
                            (preview_dir / f"{stem}.png").write_bytes(png_bytes)
                    finally:
                        pg.close()

                    page_findings, metrics = _evaluate_page_dom(
                        page_name,
                        probe,
                        png_bytes,
                        ast_ctx,
                        PILImage,
                    )
                    findings.extend(page_findings)
                    page_metrics[page_name] = metrics
            finally:
                browser.close()
    except Exception as exc:  # noqa: BLE001 — degrade gracefully when Chromium fails
        return DomLintResult(
            available=False,
            skip_reason=f"Chromium DOM lint unavailable: {type(exc).__name__}: {exc}",
        )

    # Deck-level R-DENSITY-FLATLINE: >= 8 content slides with >= 5 consecutive in < 0.08 spread
    content_coverages: list[tuple[str, float]] = []
    for svg_path in svg_paths:
        page_name = svg_path.name
        ctx = ast_contexts.get(page_name)
        role = ctx.page_role if ctx else "content"
        if role in _STRUCTURAL_ROLES:
            continue
        m = page_metrics.get(page_name)
        if m is not None:
            content_coverages.append((page_name, float(m["coverage"])))

    if len(content_coverages) >= 8:
        flagged_window: list[tuple[str, float]] | None = None
        for idx in range(len(content_coverages) - 4):
            window = content_coverages[idx:idx + 5]
            vals = [val for _, val in window]
            if min(vals) > 0.45 and (max(vals) - min(vals)) < 0.08:
                flagged_window = window
                break
        if flagged_window is not None:
            vals = [val for _, val in flagged_window]
            findings.append(
                Finding(
                    rule_id="R-DENSITY-FLATLINE",
                    tier="reflex",
                    pages=[name for name, _ in flagged_window],
                    element="deck",
                    message=(
                        f"{len(flagged_window)} consecutive content slides maintain flat visual "
                        f"coverage ({min(vals):.0%}–{max(vals):.0%}, spread < 8%)."
                    ),
                    evidence={
                        "pages": [name for name, _ in flagged_window],
                        "coverages": [round(val, 3) for val in vals],
                        "spread": round(max(vals) - min(vals), 3),
                    },
                )
            )

    return DomLintResult(
        available=True,
        findings=findings,
        page_metrics=page_metrics,
    )
