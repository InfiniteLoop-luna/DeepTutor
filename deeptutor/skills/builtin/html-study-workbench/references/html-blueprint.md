# HTML Study Workbench Blueprint & Reusable Patterns

Adapt these zero-dependency patterns when generating a study workbench `.html` file. Customize colors, Canvas equations/diagrams, card categories, and cheat-sheet tables to fit the requested topic.

## 1. CSS Shell, Inline Math Fractions, 3D Flip Cards & A4 Print Rules

```html
<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{{TOPIC_TITLE}} — 复习工作台</title>
  <style>
    :root {
      --bg: #f8fafc;
      --card: #ffffff;
      --text: #0f172a;
      --muted: #64748b;
      --primary: #2563eb;
      --primary-soft: #dbeafe;
      --accent: #e11d48;
      --warn-bg: #fffbeb;
      --warn-border: #fde68a;
      --border: #e2e8f0;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      padding: 16px;
      font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", system-ui, sans-serif;
      background: var(--bg);
      color: var(--text);
      line-height: 1.6;
    }
    .app-shell {
      max-width: 960px;
      margin: 0 auto;
    }
    .app-header {
      text-align: center;
      margin-bottom: 16px;
    }
    .app-header h1 {
      font-size: 1.35rem;
      margin: 0 0 6px;
    }
    .app-header p {
      margin: 0;
      font-size: 0.88rem;
      color: var(--muted);
    }

    /* Top 3-Tab Navigation */
    .top-tabs {
      display: grid;
      grid-template-columns: repeat(3, 1fr);
      gap: 8px;
      background: #e2e8f0;
      padding: 6px;
      border-radius: 14px;
      margin-bottom: 18px;
    }
    .top-tab-btn {
      min-height: 42px;
      border: none;
      border-radius: 10px;
      background: transparent;
      color: var(--text);
      font-size: 0.92rem;
      font-weight: 600;
      cursor: pointer;
      transition: all 0.18s ease;
    }
    .top-tab-btn.active {
      background: var(--card);
      color: var(--primary);
      box-shadow: 0 2px 8px rgba(15, 23, 42, 0.08);
    }
    .tab-panel { display: none; }
    .tab-panel.active { display: block; }

    .panel-card {
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 16px;
      padding: 18px;
      box-shadow: 0 4px 18px rgba(15, 23, 42, 0.05);
    }

    /* Inline Math Typography (Offline Safe) */
    .math {
      font-family: "Cambria Math", "Times New Roman", Georgia, serif;
      font-style: italic;
    }
    .math-rm { font-style: normal; }
    .frac {
      display: inline-flex;
      flex-direction: column;
      vertical-align: middle;
      text-align: center;
      font-size: 0.9em;
      line-height: 1.1;
      margin: 0 2px;
    }
    .frac > .num { border-bottom: 1px solid currentColor; padding: 0 3px 1px; }
    .frac > .den { padding: 1px 3px 0; }

    /* Module 1: Visual Lab Controls & Canvas */
    .sub-tabs, .filter-pills, .presets {
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
      margin-bottom: 12px;
    }
    .pill-btn {
      min-height: 36px;
      padding: 6px 12px;
      border: 1px solid var(--border);
      background: #f8fafc;
      color: var(--text);
      border-radius: 999px;
      font-size: 0.86rem;
      font-weight: 600;
      cursor: pointer;
    }
    .pill-btn.active {
      background: var(--primary);
      color: #fff;
      border-color: var(--primary);
    }
    .controls-box {
      background: #f8fafc;
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 14px;
      margin-bottom: 14px;
    }
    .slider-row {
      display: flex;
      align-items: center;
      gap: 12px;
      margin-bottom: 10px;
    }
    .slider-row label { font-weight: 600; min-width: 88px; }
    .slider-row input[type="range"] { flex: 1; accent-color: var(--primary); min-height: 32px; }
    .val-badge {
      background: var(--primary-soft);
      color: var(--primary);
      font-weight: 700;
      padding: 3px 10px;
      border-radius: 999px;
      min-width: 56px;
      text-align: center;
    }
    .info-bar {
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
      padding-top: 10px;
      border-top: 1px dashed var(--border);
      font-size: 0.86rem;
    }
    .info-tag {
      background: #fff;
      border: 1px solid var(--border);
      padding: 4px 10px;
      border-radius: 8px;
    }
    .canvas-wrap {
      width: 100%;
      aspect-ratio: 4 / 3;
      max-height: 460px;
      border: 1px solid var(--border);
      border-radius: 12px;
      overflow: hidden;
      background: #fff;
    }
    canvas { width: 100%; height: 100%; display: block; }

    /* Module 2: 3D Flip Flashcards */
    .card-stage {
      perspective: 1200px;
      margin: 14px auto;
      max-width: 680px;
    }
    .flip-card {
      position: relative;
      width: 100%;
      min-height: 290px;
      transform-style: preserve-3d;
      transition: transform 0.52s cubic-bezier(0.22, 1, 0.36, 1);
      cursor: pointer;
    }
    .flip-card.flipped { transform: rotateY(180deg); }
    .card-face {
      position: absolute;
      inset: 0;
      backface-visibility: hidden;
      -webkit-backface-visibility: hidden;
      border-radius: 16px;
      padding: 22px;
      border: 1px solid var(--border);
      background: var(--card);
      display: flex;
      flex-direction: column;
      justify-content: space-between;
      overflow-y: auto;
    }
    .card-back {
      transform: rotateY(180deg);
      background: #f8fafc;
      border-color: #bfdbfe;
    }
    .card-nav {
      display: flex;
      justify-content: center;
      align-items: center;
      gap: 12px;
      margin-top: 14px;
    }
    .nav-btn {
      min-height: 40px;
      padding: 8px 16px;
      border-radius: 10px;
      border: 1px solid var(--border);
      background: #fff;
      font-weight: 600;
      cursor: pointer;
    }

    /* Module 3: Printable Cheat Sheet */
    .print-toolbar {
      display: flex;
      justify-content: space-between;
      align-items: center;
      flex-wrap: wrap;
      gap: 10px;
      margin-bottom: 16px;
    }
    .print-btn {
      min-height: 42px;
      padding: 10px 18px;
      border: none;
      border-radius: 10px;
      background: var(--primary);
      color: #fff;
      font-weight: 700;
      cursor: pointer;
    }
    .sheet-grid {
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: 14px;
    }
    .sheet-block {
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 12px 14px;
      background: #fff;
      break-inside: avoid;
      page-break-inside: avoid;
    }
    .sheet-block.wide { grid-column: 1 / -1; }
    .sheet-block h3 {
      margin: 0 0 8px;
      font-size: 1rem;
      border-bottom: 2px solid var(--primary-soft);
      padding-bottom: 4px;
    }
    .sheet-table {
      width: 100%;
      border-collapse: collapse;
      font-size: 0.86rem;
    }
    .sheet-table th, .sheet-table td {
      border: 1px solid #cbd5e1;
      padding: 6px 8px;
      text-align: left;
    }
    .sheet-table th { background: #f1f5f9; }

    @media (max-width: 680px) {
      .top-tab-btn { font-size: 0.82rem; padding: 6px 4px; }
      .sheet-grid { grid-template-columns: 1fr; }
    }

    /* Dedicated A4 Print Layout */
    @media print {
      @page { size: A4 portrait; margin: 10mm; }
      body { background: #fff; padding: 0; font-size: 10.5pt; color: #000; }
      .no-print, .top-tabs, .print-toolbar { display: none !important; }
      .tab-panel { display: none !important; }
      #panel-print { display: block !important; }
      .panel-card { border: none; box-shadow: none; padding: 0; }
      .sheet-grid {
        display: grid;
        grid-template-columns: repeat(2, minmax(0, 1fr));
        gap: 8pt;
      }
      .sheet-block {
        border: 1px solid #94a3b8;
        border-radius: 6px;
        padding: 8pt;
        break-inside: avoid;
        page-break-inside: avoid;
      }
      .sheet-block.wide { grid-column: 1 / -1; }
    }
  </style>
</head>
```

## 2. HiDPI Canvas Plotter Helper (Discontinuity & Retina Safe)

```js
function setupHiDPICanvas(canvas) {
  const dpr = window.devicePixelRatio || 1;
  const rect = canvas.getBoundingClientRect();
  const W = Math.max(rect.width, 300);
  const H = Math.max(rect.height, 225);
  canvas.width = Math.round(W * dpr);
  canvas.height = Math.round(H * dpr);
  const ctx = canvas.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  return { ctx, W, H };
}

function plotContinuousCurve(ctx, fn, xMin, xMax, yMin, yMax, toPxX, toPxY, color, width = 2.8, dashed = false) {
  ctx.save();
  ctx.strokeStyle = color;
  ctx.lineWidth = width;
  if (dashed) ctx.setLineDash([6, 4]);
  ctx.beginPath();
  let penDown = false;
  let prevY = null;
  const steps = 600;
  const maxJump = (yMax - yMin) * 1.5;
  for (let i = 0; i <= steps; i++) {
    const x = xMin + (i / steps) * (xMax - xMin);
    const y = fn(x);
    if (!Number.isFinite(y) || y < yMin - 3 || y > yMax + 3 || (prevY !== null && Math.abs(y - prevY) > maxJump)) {
      penDown = false;
      prevY = Number.isFinite(y) ? y : null;
      continue;
    }
    const px = toPxX(x), py = toPxY(y);
    if (!penDown) { ctx.moveTo(px, py); penDown = true; }
    else { ctx.lineTo(px, py); }
    prevY = y;
  }
  ctx.stroke();
  ctx.restore();
}
```

## 3. Touch-Swipe & Keyboard Handler for 3D Flashcards

```js
let touchStartX = 0, touchStartY = 0;
cardStage.addEventListener("touchstart", (e) => {
  touchStartX = e.changedTouches[0].screenX;
  touchStartY = e.changedTouches[0].screenY;
}, { passive: true });

cardStage.addEventListener("touchend", (e) => {
  const dx = e.changedTouches[0].screenX - touchStartX;
  const dy = e.changedTouches[0].screenY - touchStartY;
  if (Math.abs(dx) > 45 && Math.abs(dx) > Math.abs(dy) * 1.3) {
    if (dx < 0) nextCard();
    else prevCard();
  }
}, { passive: true });
```

## 4. Python Generation & Structural Self-Check (`exec` Pattern)

When `exec` is available, generate and validate the `.html` deliverable in one Python script before calling `workspace_present`:

```python
from pathlib import Path
import re

out = Path("study_workbench.html")
html = """<!DOCTYPE html>
... complete HTML ...
</html>
"""
out.write_text(html, encoding="utf-8")

text = out.read_text(encoding="utf-8")
assert "<!DOCTYPE html>" in text and text.rstrip().endswith("</html>")
assert '<meta name="viewport"' in text
assert "@media print" in text
assert not re.search(r'<(?:script|link)\b[^>]+(?:src|href)=["\']https?://', text, re.I), "External CDN forbidden"
assert not re.search(r"@import\s+url\([\"']?https?://", text, re.I), "External CSS @import forbidden"
assert "\\frac" not in text and "$$" not in text, "Unrendered LaTeX found"
print(f"Validated {out.name}: {out.stat().st_size} bytes")
```
