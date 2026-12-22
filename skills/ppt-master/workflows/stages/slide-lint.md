---
description: Deterministic zero-token visual quality and anti-slop lint gate (Floor / Reflex / Finish).
---

# Slide Lint Stage

> Always-on, zero-LLM-token visual quality and anti-slop gate running after `svg_quality_checker.py` passes (and optionally at the P05 early gate). Combines pure SVG AST checks (Layer A) with headless Chromium DOM bounding-box and WCAG pixel contrast checks (Layer B).

## When to Run

Run immediately after `project_manager.py quick-verify` (or the final `svg_quality_checker.py` gate) passes in Guided Mode (`generate-pptx.md` Step 7) and Quick Mode (`quick-generate.md` §4), before `--publish-draft`. Optionally run at the P05 early gate with `--stage early`.

```bash
python3 ${SKILL_DIR}/scripts/slide_lint.py <project_path>                  # Guided Mode (after quick-verify / final checker)
python3 ${SKILL_DIR}/scripts/slide_lint.py <project_path> --quick-generate # Quick Mode (ignores spec_lock.md)
python3 ${SKILL_DIR}/scripts/slide_lint.py <project_path> --stage early    # Optional mid-roster check after P05
```

- **Serverless by default**: if a `live_preview` server is running for `<project_path>`, `slide_lint.py` reuses it; otherwise it inlines `<use data-icon>` and serves project assets via Playwright route interception with no bound port.
- **Graceful fallback**: if `playwright` or `Pillow` is unavailable, Layer A AST and cross-page checks still run and Layer B reports `skipped`. Pass `--no-dom` to force Layer A only.

---

## Tier Semantics (`Floor / Reflex / Finish`)

| Tier | Exit code | Meaning | Action |
|---|---|---|---|
| **Floor** (`F-*`) | `1` | Hard visual/readability failures (blank PNG, out-of-bounds, text overlap, text overflow, WCAG contrast failure, busy photo without scrim, broken/stretched image). | Never overridable. Fix the offending SVG and rerun `slide_lint.py`. |
| **Reflex** (`R-*`) | `2` | Default AI-slop and monotony guards (3+ identical card grids in a row, shadow spam, repeated eyebrow pills, cluttered `breathing` slide, flat typographic hierarchy, excessive CJK tracking, flat visual density across 8+ slides). | Redesign the flagged slides **or** record an explicit rationale override (below) and rerun. |
| **Finish** (`P-*`) | `0` | Advisory craft polish (minor axis alignment drift, uneven horizontal card gutters, tight `<tspan dy>` leading, unbalanced dense vertical void). | Never blocks export; fix when worthwhile. |

### Recording a Reflex Override

When a `Reflex` rule fires on a deliberate structural choice (never for `Floor` or `Finish`), record a substantive rationale (`>= 15` characters, non-generic) to `<project_path>/validation/reflex_overrides.json` and `validation/workflow.log`:

```bash
python3 ${SKILL_DIR}/scripts/slide_lint.py <project_path> \
  --override <RULE_ID> \
  --pages <slide1.svg,slide2.svg,...> \
  --reason "<specific communication/layout justification>"
```

Then rerun `slide_lint.py <project_path>`; overridden `Reflex` findings become `REFLEX[OVR]` and return exit `0` when no `Floor` or unresolved `Reflex` hits remain.

---

## Report & Token Discipline

- Writes the machine-readable report to `<project_path>/validation/visual_lint_report.json`.
- Prints a compact line-capped summary to stdout; on exit `0`, do not `cat` the JSON report into context.
- When [`visual-review`](./visual-review.md) is also requested, its Vision LLM subagents can rely on `visual_lint_report.json` having already cleared deterministic geometry, contrast, and anti-slop checks.
