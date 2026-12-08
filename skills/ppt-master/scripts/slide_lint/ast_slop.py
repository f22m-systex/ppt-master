#!/usr/bin/env python3
"""
PPT Master - Layer A Pure SVG AST & Anti-Slop Checks

Performs zero-dependency XML analysis across single slides and full decks:
shadow spam, card-grid monotony, eyebrow-pill overuse, breathing-page
clutter, flat typographic hierarchy, CJK tracking, and tight leading.

Usage:
    Imported by slide_lint.cli.

Examples:
    findings, page_contexts = analyze_ast_deck(project_path, svg_paths)

Dependencies:
    Standard library plus local project_specs / canvas_contract / drawingml helpers.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

from project_management.project_specs import parse_spec_lock
from svg_to_pptx.canvas_contract import CanvasContractError, parse_project_svg_root
from svg_to_pptx.drawingml.utils import parse_inline_style

from .rules import Finding

_NON_VISUAL_TAGS = frozenset({
    "defs",
    "clippath",
    "mask",
    "pattern",
    "symbol",
    "marker",
    "title",
    "desc",
    "metadata",
})
_STRUCTURAL_ROLES = frozenset({"cover", "toc", "section", "ending"})
_DECORATIVE_ROLES = frozenset({"background", "decoration", "watermark"})
_FILTER_URL_RE = re.compile(r"url\(\s*['\"]?#([^\s)'\"]+)['\"]?\s*\)", re.IGNORECASE)
_HEX_COLOR_RE = re.compile(r"^#([0-9a-fA-F]{6}|[0-9a-fA-F]{3})$")
_RGB_COLOR_RE = re.compile(
    r"^rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)(?:\s*,\s*([0-9.]+))?\s*\)$",
    re.IGNORECASE,
)
_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\u3040-\u30ff\uac00-\ud7af]")
_NAMED_COLORS_LUM: dict[str, float] = {
    "white": 1.0,
    "black": 0.0,
    "none": 1.0,
    "transparent": 1.0,
}


@dataclass
class CardCandidate:
    """Heuristic card <rect> extracted from SVG AST."""

    element_id: str
    x: float
    y: float
    w: float
    h: float
    rx: float
    ry: float
    has_shadow: bool


@dataclass
class PageAstContext:
    """Per-page metadata extracted during Layer A analysis."""

    filename: str
    page_role: str
    rhythm: str
    view_box: tuple[float, float]
    bg_luminance: float
    cards: list[CardCandidate]
    card_fingerprint: tuple[int, str, bool] | None
    has_eyebrow_pill: bool
    parse_error: str | None = None


def _local_name(elem: ET.Element) -> str:
    """Return lowercase XML local tag name without namespace."""
    tag = elem.tag
    if "}" in tag:
        tag = tag.rsplit("}", 1)[1]
    return tag.casefold()


def _parse_number(raw: str | None) -> float | None:
    """Parse a unitless or px-suffixed SVG length into float."""
    if raw is None:
        return None
    text = raw.strip()
    if not text:
        return None
    if text.lower().endswith("px"):
        text = text[:-2].strip()
    try:
        value = float(text)
    except ValueError:
        return None
    if value != value:  # NaN
        return None
    return value


def _elem_label(elem: ET.Element, fallback: str = "") -> str:
    """Build a readable selector label for an XML element."""
    tag = _local_name(elem)
    elem_id = (elem.get("id") or "").strip()
    if elem_id:
        return f"#{elem_id}"
    return fallback or f"<{tag}>"


def _effective_style(elem: ET.Element) -> dict[str, str]:
    """Merge inline style declarations over presentation XML attributes."""
    merged: dict[str, str] = {}
    for key in (
        "display",
        "visibility",
        "opacity",
        "fill",
        "stroke",
        "filter",
        "font-size",
        "letter-spacing",
        "baseline-shift",
        "x",
        "y",
        "width",
        "height",
        "rx",
        "ry",
    ):
        val = elem.get(key)
        if val is not None:
            merged[key] = val.strip()
    raw_style = elem.get("style")
    if raw_style:
        try:
            inline = parse_inline_style(raw_style)
        except Exception:  # noqa: BLE001
            inline = {}
        for key, val in inline.items():
            merged[key.casefold()] = str(val).strip()
    return merged


def _is_hidden(style: dict[str, str]) -> bool:
    """Return True if an element is hidden by display/visibility/opacity."""
    if style.get("display", "").casefold() == "none":
        return True
    if style.get("visibility", "").casefold() in {"hidden", "collapse"}:
        return True
    opacity = _parse_number(style.get("opacity"))
    if opacity is not None and opacity <= 0.0:
        return True
    return False


def _relative_luminance(rgb: tuple[int, int, int]) -> float:
    """Compute WCAG 2.1 relative luminance for 8-bit RGB."""
    channels: list[float] = []
    for channel in rgb:
        srgb = channel / 255.0
        if srgb <= 0.03928:
            channels.append(srgb / 12.92)
        else:
            channels.append(((srgb + 0.055) / 1.055) ** 2.4)
    return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]


def _color_luminance(raw: str | None) -> float | None:
    """Estimate luminance from a CSS hex, rgb(), or named color string."""
    if not raw:
        return None
    token = raw.strip()
    lower = token.casefold()
    if lower in _NAMED_COLORS_LUM:
        return _NAMED_COLORS_LUM[lower]
    hex_match = _HEX_COLOR_RE.fullmatch(token)
    if hex_match:
        digits = hex_match.group(1)
        if len(digits) == 3:
            r, g, b = (int(c * 2, 16) for c in digits)
        else:
            r, g, b = int(digits[0:2], 16), int(digits[2:4], 16), int(digits[4:6], 16)
        return _relative_luminance((r, g, b))
    rgb_match = _RGB_COLOR_RE.fullmatch(token)
    if rgb_match:
        r, g, b = int(rgb_match.group(1)), int(rgb_match.group(2)), int(rgb_match.group(3))
        return _relative_luminance((r, g, b))
    return None


def _load_page_rhythm_map(project_path: Path, quick_generate: bool) -> dict[str, str]:
    """Load P<NN> -> rhythm tag from spec_lock.md when available."""
    if quick_generate:
        return {}
    lock_path = project_path / "spec_lock.md"
    if not lock_path.is_file():
        return {}
    try:
        sections = parse_spec_lock(lock_path)
    except Exception:  # noqa: BLE001
        return {}
    rhythm_section = sections.get("page_rhythm")
    if not isinstance(rhythm_section, dict):
        return {}
    normalized: dict[str, str] = {}
    for key, value in rhythm_section.items():
        clean_key = key.strip().upper()
        clean_val = value.strip().casefold()
        if clean_key and clean_val:
            normalized[clean_key] = clean_val
    return normalized


def page_key_from_filename(filename: str) -> str | None:
    """Extract canonical P<NN> key from a slide filename like '04_quote.svg'."""
    match = re.search(r"(\d+)", Path(filename).stem)
    if match is None:
        return None
    num = int(match.group(1))
    return f"P{num:02d}"


def _resolve_rhythm(
    filename: str,
    page_role: str,
    rhythm_map: dict[str, str],
) -> str:
    """Resolve page rhythm tag from spec_lock or infer fallback."""
    key = page_key_from_filename(filename)
    if key and key in rhythm_map:
        return rhythm_map[key]
    if page_role in _STRUCTURAL_ROLES:
        return "anchor"
    return "dense"


def _collect_shadow_filter_ids(root: ET.Element) -> set[str]:
    """Identify <filter id='...'> definitions that implement drop shadows."""
    shadow_ids: set[str] = set()
    for elem in root.iter():
        if _local_name(elem) != "filter":
            continue
        fid = (elem.get("id") or "").strip()
        if not fid:
            continue
        child_tags = {_local_name(child) for child in elem.iter() if child is not elem}
        if "fedropshadow" in child_tags:
            shadow_ids.add(fid)
            continue
        if "fegaussianblur" in child_tags and (
            "feoffset" in child_tags or "fecomposite" in child_tags or "femerge" in child_tags
        ):
            # Exclude pure glow filters when id clearly marks glow and no offset exists
            if "feoffset" in child_tags or "shadow" in fid.casefold():
                shadow_ids.add(fid)
    return shadow_ids


def _filter_id_from_style(style: dict[str, str]) -> str | None:
    """Return local filter id referenced by element's filter property."""
    raw = style.get("filter")
    if not raw or raw.casefold() == "none":
        return None
    match = _FILTER_URL_RE.search(raw)
    return match.group(1) if match else None


def _all_text_content(elem: ET.Element) -> str:
    """Return concatenated text inside a <text> element."""
    return "".join(elem.itertext())


def _peer_card_clusters(cards: list[CardCandidate]) -> list[list[CardCandidate]]:
    """Group cards of similar dimensions into peer clusters of size >= 2."""
    if len(cards) < 2:
        return []
    used: set[int] = set()
    clusters: list[list[CardCandidate]] = []
    for i, base in enumerate(cards):
        if i in used:
            continue
        group = [base]
        used.add(i)
        for j in range(i + 1, len(cards)):
            if j in used:
                continue
            other = cards[j]
            if (
                abs(other.w - base.w) <= 0.15 * max(base.w, 1.0)
                and abs(other.h - base.h) <= 0.15 * max(base.h, 1.0)
            ):
                group.append(other)
                used.add(j)
        if len(group) >= 2:
            clusters.append(group)
    clusters.sort(key=len, reverse=True)
    return clusters


def _cluster_axis(cluster: list[CardCandidate]) -> str:
    """Classify spatial arrangement of a peer-card cluster."""
    y_centers = [c.y + c.h / 2.0 for c in cluster]
    x_centers = [c.x + c.w / 2.0 for c in cluster]

    distinct_rows: list[float] = []
    for yc in sorted(y_centers):
        if not distinct_rows or abs(yc - distinct_rows[-1]) > 24.0:
            distinct_rows.append(yc)

    distinct_cols: list[float] = []
    for xc in sorted(x_centers):
        if not distinct_cols or abs(xc - distinct_cols[-1]) > 24.0:
            distinct_cols.append(xc)

    if len(distinct_rows) <= 1:
        return "row"
    if len(distinct_cols) <= 1:
        return "col"
    return "grid"


def _analyze_single_page(
    svg_path: Path,
    rhythm_map: dict[str, str],
) -> tuple[list[Finding], PageAstContext]:
    """Run all page-scoped Layer A rules on one SVG file."""
    filename = svg_path.name
    findings: list[Finding] = []

    try:
        raw_text = svg_path.read_text(encoding="utf-8")
        root = ET.fromstring(raw_text)
        viewbox = parse_project_svg_root(root, context=filename)
        vb_w, vb_h = viewbox.pixel_dimensions
    except (OSError, ET.ParseError, CanvasContractError) as exc:
        ctx = PageAstContext(
            filename=filename,
            page_role="content",
            rhythm="dense",
            view_box=(1280.0, 720.0),
            bg_luminance=1.0,
            cards=[],
            card_fingerprint=None,
            has_eyebrow_pill=False,
            parse_error=str(exc),
        )
        return findings, ctx

    page_role = (root.get("data-pptx-page-role") or "content").strip().casefold()
    rhythm = _resolve_rhythm(filename, page_role, rhythm_map)
    shadow_filter_ids = _collect_shadow_filter_ids(root)
    canvas_area = max(vb_w * vb_h, 1.0)

    # Walk tree with inherited font-size, letter-spacing, decorative role, shadow context
    root_style = _effective_style(root)
    init_font_size = _parse_number(root_style.get("font-size")) or 16.0
    init_letter_spacing = _parse_number(root_style.get("letter-spacing")) or 0.0

    bg_luminance = 1.0
    bg_found = False

    shadowed_elements: list[str] = []
    cards: list[CardCandidate] = []
    pill_rects: list[tuple[str, float, float, float, float]] = []
    text_records: list[tuple[str, float, float, float, str, float]] = []
    # (label, x, y, font_size, text_str, letter_spacing)

    def walk(
        elem: ET.Element,
        inherited_fs: float,
        inherited_ls: float,
        in_decorative: bool,
        in_shadow: bool,
    ) -> None:
        nonlocal bg_luminance, bg_found

        tag = _local_name(elem)
        if tag in _NON_VISUAL_TAGS:
            return

        style = _effective_style(elem)
        if _is_hidden(style):
            return

        role = (elem.get("data-pptx-role") or "").strip().casefold()
        is_decorative = (
            in_decorative
            or role in _DECORATIVE_ROLES
            or elem.get("data-pptx-morph-staging", "").strip().casefold() == "true"
        )

        cur_fs = _parse_number(style.get("font-size")) or inherited_fs
        cur_ls = _parse_number(style.get("letter-spacing"))
        if cur_ls is None:
            cur_ls = inherited_ls

        filter_id = _filter_id_from_style(style)
        elem_has_shadow = bool(filter_id and filter_id in shadow_filter_ids)
        if elem_has_shadow and not is_decorative:
            shadowed_elements.append(_elem_label(elem))
        cur_shadow = in_shadow or elem_has_shadow

        if tag == "rect" and not is_decorative:
            rx_x = _parse_number(style.get("x")) or 0.0
            rx_y = _parse_number(style.get("y")) or 0.0
            rw = _parse_number(style.get("width")) or 0.0
            rh = _parse_number(style.get("height")) or 0.0
            rrx = _parse_number(style.get("rx")) or 0.0
            rry = _parse_number(style.get("ry")) or 0.0

            if (
                not bg_found
                and rx_x <= 2.0
                and rx_y <= 2.0
                and rw >= 0.95 * vb_w
                and rh >= 0.95 * vb_h
            ):
                lum = _color_luminance(style.get("fill"))
                if lum is not None:
                    bg_luminance = lum
                bg_found = True
            else:
                area_ratio = (rw * rh) / canvas_area
                # Card candidate
                if (
                    0.04 <= area_ratio <= 0.45
                    and rw < 0.85 * vb_w
                    and rh < 0.85 * vb_h
                    and rw >= 24.0
                    and rh >= 24.0
                ):
                    cards.append(
                        CardCandidate(
                            element_id=_elem_label(elem, "<rect>"),
                            x=rx_x,
                            y=rx_y,
                            w=rw,
                            h=rh,
                            rx=rrx,
                            ry=rry,
                            has_shadow=cur_shadow,
                        )
                    )
                # Pill eyebrow candidate
                if (
                    12.0 <= rh <= 42.0
                    and rw <= 280.0
                    and rx_y <= 0.32 * vb_h
                    and max(rrx, rry) >= 0.35 * rh
                ):
                    pill_rects.append((_elem_label(elem, "<rect>"), rx_x, rx_y, rw, rh))

        elif tag == "rect" and role == "background" and not bg_found:
            lum = _color_luminance(style.get("fill"))
            if lum is not None:
                bg_luminance = lum
            bg_found = True

        if tag == "text":
            if not is_decorative:
                tx = _parse_number(style.get("x")) or 0.0
                ty = _parse_number(style.get("y")) or 0.0
                full_str = _all_text_content(elem)
                if full_str.strip():
                    text_records.append(
                        (_elem_label(elem, "<text>"), tx, ty, cur_fs, full_str, cur_ls)
                    )

                # Check CJK tracking on <text> and <tspan>
                if _CJK_RE.search(full_str) and cur_fs > 0 and cur_ls > 0.05 * cur_fs:
                    findings.append(
                        Finding(
                            rule_id="R-CJK-TRACKING",
                            tier="reflex",
                            pages=[filename],
                            element=_elem_label(elem, "<text>"),
                            message=(
                                f"CJK letter-spacing={cur_ls:.1f} on font-size={cur_fs:.1f} "
                                f"({cur_ls / cur_fs:.1%} > 5%)."
                            ),
                            evidence={
                                "letter_spacing": cur_ls,
                                "font_size": cur_fs,
                                "ratio": round(cur_ls / cur_fs, 4),
                            },
                        )
                    )

                # Check <tspan> tight leading & tspan-level CJK tracking
                for child in elem:
                    if _local_name(child) != "tspan":
                        continue
                    c_style = _effective_style(child)
                    if _is_hidden(c_style):
                        continue
                    c_fs = _parse_number(c_style.get("font-size")) or cur_fs
                    c_ls = _parse_number(c_style.get("letter-spacing"))
                    if c_ls is None:
                        c_ls = cur_ls
                    c_text = _all_text_content(child)
                    if (
                        c_text.strip()
                        and _CJK_RE.search(c_text)
                        and c_fs > 0
                        and c_ls > 0.05 * c_fs
                        and c_ls != cur_ls
                    ):
                        findings.append(
                            Finding(
                                rule_id="R-CJK-TRACKING",
                                tier="reflex",
                                pages=[filename],
                                element=_elem_label(child, _elem_label(elem, "<tspan>")),
                                message=(
                                    f"CJK tspan letter-spacing={c_ls:.1f} on "
                                    f"font-size={c_fs:.1f} ({c_ls / c_fs:.1%} > 5%)."
                                ),
                                evidence={
                                    "letter_spacing": c_ls,
                                    "font_size": c_fs,
                                    "ratio": round(c_ls / c_fs, 4),
                                },
                            )
                        )

                    baseline_shift = c_style.get("baseline-shift", "").casefold()
                    if baseline_shift in {"super", "sub"}:
                        continue
                    dy = _parse_number(child.get("dy"))
                    has_x = child.get("x") is not None
                    if (
                        dy is not None
                        and dy > 0.0
                        and (has_x or dy >= 0.35 * c_fs)
                        and c_fs > 0
                        and dy < 1.10 * c_fs
                    ):
                        findings.append(
                            Finding(
                                rule_id="P-LEADING-TIGHT",
                                tier="finish",
                                pages=[filename],
                                element=_elem_label(elem, "<text>"),
                                message=(
                                    f"Tight line leading dy={dy:.1f} on "
                                    f"font-size={c_fs:.1f} ({dy / c_fs:.2f}x < 1.10x)."
                                ),
                                evidence={
                                    "dy": dy,
                                    "font_size": c_fs,
                                    "ratio": round(dy / c_fs, 3),
                                },
                            )
                        )
            return

        for child in elem:
            walk(child, cur_fs, cur_ls, is_decorative, cur_shadow)

    for child in root:
        walk(child, init_font_size, init_letter_spacing, False, False)

    # R-SHADOW-SPAM
    peer_clusters = _peer_card_clusters(cards)
    light_peer_shadow = (
        bg_luminance > 0.75
        and any(
            len(cluster) >= 3 and all(card.has_shadow for card in cluster)
            for cluster in peer_clusters
        )
    )
    if len(shadowed_elements) > 3 or light_peer_shadow:
        findings.append(
            Finding(
                rule_id="R-SHADOW-SPAM",
                tier="reflex",
                pages=[filename],
                element=shadowed_elements[0] if shadowed_elements else "slide",
                message=(
                    f"Excessive drop shadows ({len(shadowed_elements)} shadowed elements"
                    + ("; peer cards all shadowed on light background" if light_peer_shadow else "")
                    + ")."
                ),
                evidence={
                    "shadow_count": len(shadowed_elements),
                    "elements": shadowed_elements[:6],
                    "light_peer_shadow": light_peer_shadow,
                    "bg_luminance": round(bg_luminance, 3),
                },
            )
        )

    # R-BREATHING-CLUTTER
    rounded_cards = [c for c in cards if max(c.rx, c.ry) > 0]
    if rhythm == "breathing" and (len(rounded_cards) >= 3 or len(text_records) >= 8):
        findings.append(
            Finding(
                rule_id="R-BREATHING-CLUTTER",
                tier="reflex",
                pages=[filename],
                element="slide",
                message=(
                    f"Slide tagged 'breathing' has {len(rounded_cards)} rounded cards and "
                    f"{len(text_records)} <text> elements."
                ),
                evidence={
                    "rhythm": rhythm,
                    "rounded_cards": len(rounded_cards),
                    "text_count": len(text_records),
                },
            )
        )

    # R-HIERARCHY-FLAT (content slides only)
    if page_role not in _STRUCTURAL_ROLES and len(text_records) >= 3:
        sized = [
            (rec[3], max(1, len(rec[4].strip())))
            for rec in text_records
            if rec[3] >= 12.0
        ]
        if len(sized) >= 3:
            max_fs = max(fs for fs, _ in sized)
            smaller = [(fs, wt) for fs, wt in sized if fs < max_fs - 0.01]
            if not smaller:
                dominant_body = max_fs
            else:
                smaller.sort(key=lambda item: item[0])
                total_wt = sum(wt for _, wt in smaller)
                acc = 0
                dominant_body = smaller[0][0]
                for fs, wt in smaller:
                    acc += wt
                    if acc >= total_wt / 2.0:
                        dominant_body = fs
                        break
            ratio = max_fs / dominant_body if dominant_body > 0 else 1.0
            if ratio < 1.35:
                findings.append(
                    Finding(
                        rule_id="R-HIERARCHY-FLAT",
                        tier="reflex",
                        pages=[filename],
                        element="slide",
                        message=(
                            f"Flat typographic hierarchy: max={max_fs:.1f}px vs "
                            f"body={dominant_body:.1f}px (ratio={ratio:.2f}x < 1.35x)."
                        ),
                        evidence={
                            "max_font_size": max_fs,
                            "dominant_body_font_size": dominant_body,
                            "ratio": round(ratio, 3),
                        },
                    )
                )

    # Compute card fingerprint for deck-level R-CARD-MONOTONY
    card_fingerprint: tuple[int, str, bool] | None = None
    if peer_clusters:
        main_cluster = peer_clusters[0]
        if len(main_cluster) >= 2:
            axis = _cluster_axis(main_cluster)
            rounded = any(max(c.rx, c.ry) > 0 for c in main_cluster)
            card_fingerprint = (len(main_cluster), axis, rounded)

    # Detect eyebrow pill for deck-level R-EYEBROW-PILL
    has_eyebrow_pill = False
    if pill_rects and text_records:
        for _, px, py, pw, ph in pill_rects:
            for _, tx, ty, tfs, tstr, _ in text_records:
                if len(tstr.strip()) > 28:
                    continue
                if (
                    px - 10.0 <= tx <= px + pw + 10.0
                    and py - 10.0 <= ty <= py + ph + 14.0
                ):
                    has_larger_title = any(
                        other_fs >= tfs * 1.4 and other_y >= py
                        for _, _, other_y, other_fs, _, _ in text_records
                    )
                    if has_larger_title:
                        has_eyebrow_pill = True
                        break
            if has_eyebrow_pill:
                break

    ctx = PageAstContext(
        filename=filename,
        page_role=page_role,
        rhythm=rhythm,
        view_box=(vb_w, vb_h),
        bg_luminance=bg_luminance,
        cards=cards,
        card_fingerprint=card_fingerprint,
        has_eyebrow_pill=has_eyebrow_pill,
    )
    return findings, ctx


def analyze_ast_deck(
    project_path: Path,
    svg_paths: list[Path],
    *,
    quick_generate: bool = False,
) -> tuple[list[Finding], dict[str, PageAstContext]]:
    """Run Layer A single-page and cross-page checks across the given slides."""
    rhythm_map = _load_page_rhythm_map(project_path, quick_generate)
    findings: list[Finding] = []
    contexts: dict[str, PageAstContext] = {}
    ordered_contexts: list[PageAstContext] = []

    for svg_path in svg_paths:
        page_findings, ctx = _analyze_single_page(svg_path, rhythm_map)
        findings.extend(page_findings)
        contexts[ctx.filename] = ctx
        ordered_contexts.append(ctx)

    content_pages = [
        ctx for ctx in ordered_contexts
        if ctx.page_role not in _STRUCTURAL_ROLES and ctx.parse_error is None
    ]

    # R-CARD-MONOTONY: >= 3 consecutive content slides with identical card fingerprint
    run: list[PageAstContext] = []
    prev_fp: tuple[int, str, bool] | None = None
    for ctx in content_pages:
        if ctx.card_fingerprint is not None and ctx.card_fingerprint == prev_fp:
            run.append(ctx)
        else:
            if len(run) >= 3 and prev_fp is not None:
                findings.append(
                    Finding(
                        rule_id="R-CARD-MONOTONY",
                        tier="reflex",
                        pages=[c.filename for c in run],
                        element="deck",
                        message=(
                            f"{len(run)} consecutive content slides repeat the same "
                            f"{prev_fp[0]}-card {prev_fp[1]} grid "
                            f"({'rounded' if prev_fp[2] else 'sharp'})."
                        ),
                        evidence={
                            "fingerprint": {
                                "count": prev_fp[0],
                                "axis": prev_fp[1],
                                "rounded": prev_fp[2],
                            },
                            "run_length": len(run),
                        },
                    )
                )
            run = [ctx] if ctx.card_fingerprint is not None else []
            prev_fp = ctx.card_fingerprint
    if len(run) >= 3 and prev_fp is not None:
        findings.append(
            Finding(
                rule_id="R-CARD-MONOTONY",
                tier="reflex",
                pages=[c.filename for c in run],
                element="deck",
                message=(
                    f"{len(run)} consecutive content slides repeat the same "
                    f"{prev_fp[0]}-card {prev_fp[1]} grid "
                    f"({'rounded' if prev_fp[2] else 'sharp'})."
                ),
                evidence={
                    "fingerprint": {
                        "count": prev_fp[0],
                        "axis": prev_fp[1],
                        "rounded": prev_fp[2],
                    },
                    "run_length": len(run),
                },
            )
        )

    # R-EYEBROW-PILL: >= 3 consecutive content slides or > 50% (when >= 4 content slides)
    pill_pages = [ctx.filename for ctx in content_pages if ctx.has_eyebrow_pill]
    max_streak = 0
    cur_streak = 0
    streak_pages: list[str] = []
    best_streak_pages: list[str] = []
    for ctx in content_pages:
        if ctx.has_eyebrow_pill:
            cur_streak += 1
            streak_pages.append(ctx.filename)
            if cur_streak > max_streak:
                max_streak = cur_streak
                best_streak_pages = list(streak_pages)
        else:
            cur_streak = 0
            streak_pages = []

    if max_streak >= 3 or (len(content_pages) >= 4 and len(pill_pages) > len(content_pages) / 2.0):
        flagged_pages = best_streak_pages if max_streak >= 3 else pill_pages
        findings.append(
            Finding(
                rule_id="R-EYEBROW-PILL",
                tier="reflex",
                pages=flagged_pages,
                element="deck",
                message=(
                    f"Eyebrow pill badge repeats across {len(flagged_pages)} content slides "
                    f"(max streak={max_streak}, total={len(pill_pages)}/{len(content_pages)})."
                ),
                evidence={
                    "max_streak": max_streak,
                    "pill_pages": pill_pages,
                    "content_slide_count": len(content_pages),
                },
            )
        )

    return findings, contexts
