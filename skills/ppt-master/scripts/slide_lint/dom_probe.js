async ({ svgContent, width, height }) => {
  document.documentElement.innerHTML =
    '<head><style>html,body{margin:0;padding:0;background:#FFFFFF;overflow:hidden}'
    + 'svg{display:block;width:' + width + 'px;height:' + height + 'px}</style></head>'
    + '<body>' + svgContent + '</body>';

  if (document.fonts && document.fonts.ready) {
    try {
      await document.fonts.ready;
    } catch (_) {
      // Ignore font readiness errors and measure what rendered.
    }
  }
  await new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));

  const svg = document.querySelector('svg');
  if (!svg) {
    return { error: 'No <svg> element found after injection' };
  }

  const vbAttr = svg.getAttribute('viewBox') || '';
  const vbParts = vbAttr.trim().split(/[\s,]+/).map(Number);
  const vbX = vbParts.length === 4 && Number.isFinite(vbParts[0]) ? vbParts[0] : 0;
  const vbY = vbParts.length === 4 && Number.isFinite(vbParts[1]) ? vbParts[1] : 0;
  const vbW = vbParts.length === 4 && vbParts[2] > 0 ? vbParts[2] : width;
  const vbH = vbParts.length === 4 && vbParts[3] > 0 ? vbParts[3] : height;

  const svgRect = svg.getBoundingClientRect();
  const sx = svgRect.width > 0 ? vbW / svgRect.width : 1;
  const sy = svgRect.height > 0 ? vbH / svgRect.height : 1;

  const toVbRect = (r) => ({
    x: (r.left - svgRect.left) * sx + vbX,
    y: (r.top - svgRect.top) * sy + vbY,
    w: r.width * sx,
    h: r.height * sy,
  });

  const nonVisualTags = new Set([
    'defs', 'clippath', 'mask', 'pattern', 'symbol', 'marker', 'title', 'desc', 'metadata',
  ]);
  const decorativeRoles = new Set(['background', 'decoration', 'watermark']);

  const isVisibleElement = (el) => {
    let cur = el;
    while (cur && cur.nodeType === 1) {
      const tag = (cur.localName || cur.tagName || '').toLowerCase();
      if (nonVisualTags.has(tag)) return false;
      const cs = window.getComputedStyle(cur);
      if (cs.display === 'none' || cs.visibility === 'hidden' || cs.visibility === 'collapse') {
        return false;
      }
      const op = parseFloat(cs.opacity);
      if (Number.isFinite(op) && op <= 0) return false;
      if (cur === svg) break;
      cur = cur.parentElement;
    }
    return true;
  };

  const effectiveOpacity = (el) => {
    let total = 1.0;
    let cur = el;
    while (cur && cur.nodeType === 1) {
      const cs = window.getComputedStyle(cur);
      const op = parseFloat(cs.opacity);
      if (Number.isFinite(op)) total *= op;
      if (cur === svg) break;
      cur = cur.parentElement;
    }
    return total;
  };

  const roleContext = (el) => {
    let role = '';
    let morphStaging = false;
    let hasClip = false;
    let boundsRect = null;
    let groupId = '';
    let cur = el;
    while (cur && cur.nodeType === 1 && cur !== svg) {
      if (!role) {
        const r = (cur.getAttribute('data-pptx-role') || '').trim().toLowerCase();
        if (r) role = r;
      }
      if ((cur.getAttribute('data-pptx-morph-staging') || '').trim().toLowerCase() === 'true') {
        morphStaging = true;
      }
      if (cur.getAttribute('clip-path') || (cur.style && cur.style.clipPath)) {
        hasClip = true;
      }
      if (!boundsRect) {
        const b = cur.getAttribute('data-pptx-bounds');
        if (b) {
          const nums = b.trim().split(/[\s,]+/).map(Number);
          if (nums.length === 4 && nums.every(Number.isFinite)) {
            boundsRect = { x: nums[0], y: nums[1], w: nums[2], h: nums[3] };
            if (!groupId && cur.id) groupId = cur.id;
          }
        }
      }
      if (!groupId && cur.tagName && cur.tagName.toLowerCase() === 'g' && cur.id) {
        groupId = cur.id;
      }
      cur = cur.parentElement;
    }
    return { role, morphStaging, hasClip, boundsRect, groupId };
  };

  const parseRgb = (raw) => {
    if (!raw) return null;
    const m = raw.match(/rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)(?:\s*,\s*([0-9.]+))?\s*\)/i);
    if (!m) return null;
    const a = m[4] !== undefined ? parseFloat(m[4]) : 1.0;
    if (Number.isFinite(a) && a <= 0.05) return null;
    return [parseInt(m[1], 10), parseInt(m[2], 10), parseInt(m[3], 10)];
  };

  const parseFontWeight = (raw) => {
    if (!raw) return 400;
    const lower = String(raw).trim().toLowerCase();
    if (lower === 'bold' || lower === 'bolder') return 700;
    if (lower === 'normal' || lower === 'lighter') return 400;
    const num = parseFloat(lower);
    return Number.isFinite(num) ? num : 400;
  };

  const elemLabel = (el) => {
    const tag = (el.localName || el.tagName || '').toLowerCase();
    return el.id ? '#' + el.id : '<' + tag + '>';
  };

  // 1. Collect visible <text> elements
  const texts = [];
  for (const el of svg.querySelectorAll('text')) {
    if (!isVisibleElement(el)) continue;
    const content = (el.textContent || '').trim();
    if (!content) continue;
    const rect = el.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) continue;

    const bbox = toVbRect(rect);
    const ctx = roleContext(el);
    const cs = window.getComputedStyle(el);
    let fs = parseFloat(cs.fontSize);
    if (!Number.isFinite(fs) || fs <= 0) fs = 16;
    let fw = parseFontWeight(cs.fontWeight);

    let fillRgb = parseRgb(cs.fill);
    const explicitTextFill = el.getAttribute('fill') || (el.style && el.style.fill) || '';
    if (!explicitTextFill) {
      const tspans = Array.from(el.querySelectorAll('tspan')).filter((t) => (t.textContent || '').trim().length > 0);
      if (tspans.length > 0) {
        const tCs = window.getComputedStyle(tspans[0]);
        const tFill = parseRgb(tCs.fill);
        if (tFill !== null) fillRgb = tFill;
        else if ((tCs.fill || '').includes('url(')) fillRgb = null;
        const tFs = parseFloat(tCs.fontSize);
        if (Number.isFinite(tFs) && tFs > 0) fs = Math.max(fs, tFs);
      }
    }

    texts.push({
      id: elemLabel(el),
      groupId: ctx.groupId,
      boundsRect: ctx.boundsRect,
      bbox,
      fontSize: fs * sy,
      fontWeight: fw,
      fillRgb,
      opacity: effectiveOpacity(el),
      text: content.slice(0, 80),
      isDecorative: decorativeRoles.has(ctx.role) || ctx.morphStaging,
    });
  }

  // 2. Collect visible leaf elements for OOB & coverage
  const leafSelector = 'rect, circle, ellipse, line, polyline, polygon, path, image, text';
  const elements = [];
  const cards = [];
  const canvasArea = Math.max(vbW * vbH, 1);

  for (const el of svg.querySelectorAll(leafSelector)) {
    if (!isVisibleElement(el)) continue;
    const tag = (el.localName || el.tagName || '').toLowerCase();
    const rect = el.getBoundingClientRect();
    if (rect.width <= 0 && rect.height <= 0) continue;

    const bbox = toVbRect(rect);
    const ctx = roleContext(el);
    const isFullCanvasRect = tag === 'rect' && bbox.w >= 0.95 * vbW && bbox.h >= 0.95 * vbH;
    const isFullBleedImage = tag === 'image' && bbox.w >= 0.95 * vbW && bbox.h >= 0.95 * vbH;

    elements.push({
      id: elemLabel(el),
      tag,
      bbox,
      role: ctx.role,
      morphStaging: ctx.morphStaging,
      hasClip: ctx.hasClip,
      isFullCanvasRect,
      isFullBleedImage,
    });

    if (
      tag === 'rect'
      && !decorativeRoles.has(ctx.role)
      && !ctx.morphStaging
      && !isFullCanvasRect
    ) {
      const areaRatio = (bbox.w * bbox.h) / canvasArea;
      if (areaRatio >= 0.04 && areaRatio <= 0.45 && bbox.w < 0.85 * vbW && bbox.h < 0.85 * vbH && bbox.w >= 24 && bbox.h >= 24) {
        const rx = parseFloat(el.getAttribute('rx') || '0') || 0;
        const ry = parseFloat(el.getAttribute('ry') || '0') || 0;
        cards.push({
          id: elemLabel(el),
          groupId: ctx.groupId,
          bbox,
          rx: Math.max(rx, ry),
        });
      }
    }
  }

  // 3. Collect direct root content groups
  const rootGroups = [];
  for (const child of svg.children) {
    if ((child.localName || child.tagName || '').toLowerCase() !== 'g') continue;
    if (!isVisibleElement(child)) continue;
    const role = (child.getAttribute('data-pptx-role') || '').trim().toLowerCase();
    if (decorativeRoles.has(role)) continue;
    if ((child.getAttribute('data-pptx-morph-staging') || '').trim().toLowerCase() === 'true') continue;
    const rect = child.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) continue;
    rootGroups.push({
      id: elemLabel(child),
      bbox: toVbRect(rect),
      role,
    });
  }

  // 4. Probe <image> natural dimensions
  const images = [];
  for (const imgEl of svg.querySelectorAll('image')) {
    if (!isVisibleElement(imgEl)) continue;
    const rect = imgEl.getBoundingClientRect();
    const bbox = toVbRect(rect);
    const href =
      imgEl.getAttribute('href')
      || imgEl.getAttributeNS('http://www.w3.org/1999/xlink', 'href')
      || '';
    const par = (imgEl.getAttribute('preserveAspectRatio') || 'xMidYMid meet').trim();

    let probe = { ok: false, naturalWidth: 0, naturalHeight: 0 };
    if (href.trim()) {
      const resolvedUrl = new URL(href.trim(), document.baseURI).href;
      probe = await new Promise((resolve) => {
        const loader = new Image();
        let settled = false;
        const timer = setTimeout(() => {
          if (!settled) {
            settled = true;
            resolve({ ok: false, naturalWidth: 0, naturalHeight: 0, timeout: true });
          }
        }, 3000);
        loader.onload = () => {
          if (!settled) {
            settled = true;
            clearTimeout(timer);
            resolve({
              ok: loader.naturalWidth > 0,
              naturalWidth: loader.naturalWidth,
              naturalHeight: loader.naturalHeight,
            });
          }
        };
        loader.onerror = () => {
          if (!settled) {
            settled = true;
            clearTimeout(timer);
            resolve({ ok: false, naturalWidth: 0, naturalHeight: 0 });
          }
        };
        loader.src = resolvedUrl;
      });
    }

    images.push({
      id: elemLabel(imgEl),
      href,
      bbox,
      preserveAspectRatio: par,
      naturalWidth: probe.naturalWidth,
      naturalHeight: probe.naturalHeight,
      loadOk: probe.ok,
    });
  }

  // 5. Compute 32x18 coverage grid & content hull over non-background elements
  const cols = 32;
  const rows = 18;
  const grid = new Uint8Array(cols * rows);
  let minX = vbW;
  let minY = vbH;
  let maxX = 0;
  let maxY = 0;
  let hasContent = false;

  for (const el of elements) {
    if (decorativeRoles.has(el.role) || el.morphStaging || el.isFullCanvasRect || el.isFullBleedImage) {
      continue;
    }
    const x0 = Math.max(0, el.bbox.x);
    const y0 = Math.max(0, el.bbox.y);
    const x1 = Math.min(vbW, el.bbox.x + el.bbox.w);
    const y1 = Math.min(vbH, el.bbox.y + el.bbox.h);
    if (x1 <= x0 || y1 <= y0) continue;

    hasContent = true;
    if (x0 < minX) minX = x0;
    if (y0 < minY) minY = y0;
    if (x1 > maxX) maxX = x1;
    if (y1 > maxY) maxY = y1;

    const c0 = Math.max(0, Math.floor((x0 / vbW) * cols));
    const c1 = Math.min(cols - 1, Math.floor(((x1 - 0.001) / vbW) * cols));
    const r0 = Math.max(0, Math.floor((y0 / vbH) * rows));
    const r1 = Math.min(rows - 1, Math.floor(((y1 - 0.001) / vbH) * rows));
    for (let r = r0; r <= r1; r += 1) {
      for (let c = c0; c <= c1; c += 1) {
        grid[r * cols + c] = 1;
      }
    }
  }

  let occupied = 0;
  for (let i = 0; i < grid.length; i += 1) {
    occupied += grid[i];
  }

  return {
    viewBox: { x: vbX, y: vbY, width: vbW, height: vbH },
    texts,
    elements,
    cards,
    rootGroups,
    images,
    coverage: occupied / (cols * rows),
    contentHull: hasContent ? { minX, minY, maxX, maxY } : null,
  };
}
