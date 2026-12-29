---
name: html-study-workbench
description: Generate a self-contained, zero-dependency single-file HTML study workbench
  combining an interactive visual/Canvas lab, 20-25 3D flip flashcards, and an A4
  printable review sheet for any academic topic or chapter. Trigger when the user
  says "生成某某知识点的复习工作台", "复习台", asks for知识点记忆卡片 HTML, an interactive study HTML page,
  or wants flashcards, interactive plots/diagrams, and printable A4 cheat sheets in
  one offline .html file.
metadata:
  tags: tool, study, html
---

# HTML Study Workbench Generator

Build a completely self-contained, zero-dependency single-file `.html` study application that integrates interactive visual exploration, 3D flip flashcards, and an A4 printable cheat sheet for any target academic topic.

Before writing code, read `references/html-blueprint.md` (`read_skill("html-study-workbench", file="references/html-blueprint.md")`) for battle-tested CSS/JS patterns (HiDPI Canvas coordinate plotter, CSS 3D flip + touch swipe, inline math fraction styling, `@media print` A4 two-column layout, and validation script).

## Runtime & Delivery

1. **Ground or reuse existing material first**:
   - If the user references an existing workbench ID (`wb_...`) or asks to revise / expand an earlier workbench, call `study_workbench(action="get", workbench_id="...")` (or `action="list"` to locate it by subject/query) to read its current HTML and metadata before editing.
   - For a textbook section selected in the Workbench UI or already linked to a workbench, call `study_workbench(action="textbook", textbook_section_id="…")` before drafting. Follow `next_page` to read the section, and cite the edition, volume, chapter, and printed pages in the workbench. If the source cannot be read, ask for the relevant pages. For a high-school physics or chemistry topic without a section ID, look up its title or a short keyword with the same action and use the requested scope to choose the section.
   - If the user mounted knowledge bases (`rag`) or attached sources (`read_source`), retrieve the syllabus scope, definitions, formulas, and exam pitfalls from them first.
   - Preserve any explicit user constraints (grade level, textbook edition, card count, sub-topics, or language). Default to **20–25 flashcards** when unspecified.
2. **Produce, validate, and archive the `.html` deliverable**:
   - **When `exec` is available in this turn**:
     1. Use `exec` (`language: python`) to write a UTF-8 file (e.g. `<topic-slug>-workbench.html`) in the turn working directory and run structural assertions in the same call (no external `http://`/`https://` assets, all 3 tabs present, flashcard count meets target, `@media print` present, no raw `$...$` or `\frac` LaTeX strings, ends with `</html>`).
     2. Call `workspace_present` on the returned workspace-relative path so the user gets an inline preview/download card in chat.
     3. Call `study_workbench` (`action="save"`, passing `path=<exact workspace-relative path>`, `title`, `subject` from `math`/`physics`/`chemistry`/`biology`/`chinese`/`english`/`history`/`geography`/`politics`/`computing`/`general`, `category` such as `"函数与基本初等函数"` or `"牛顿运动定律"`, `stage` from `primary`/`junior-high`/`senior-high`/`university`/`general`, `tags`, `summary`, and `workbench_id` if updating an existing workbench) so it is filed into Learning Space → Study Workbenches (`/space/workbenches`).
   - **When `exec` is not available in this turn**:
     1. Call `study_workbench` (`action="save"`, passing the full `html`, `title`, `subject`, `category`, `stage`, `tags`, `summary`) to archive the workbench into `/space/workbenches`.
     2. Also output the complete, un-truncated `.html` source inside a single ` ```html ` block—never use `// ... omit remaining cards ...` placeholders—and mention that it has been saved to **知识点工作台 (`/space/workbenches`)**.
   - For a textbook-based workbench, pass the same `textbook_section_id` when saving. Use the textbook's definitions, model assumptions, and experiment objectives as the scope. Label original examples separately from textbook examples. Treat extracted symbols as uncertain when the text layer is incomplete.

## Core Architecture

### 1. Zero External Dependencies (Strict Offline Guarantee)
- Inline every `<style>` rule, `<script>` handler, SVG/Canvas graphic, and symbol inside one `.html` file.
- **Never** link external CDNs, stylesheets, scripts, icon libraries, or web fonts (`<script src="http...">`, `<link href="http...">`, `@import url(...)`). The file must open instantaneously offline on desktop and mobile browsers.

### 2. Three-Tab Responsive Layout
Provide a sticky/top responsive navigation bar switching cleanly between three modules:
- **Tab 1 — `1. 交互图像实验室` / `1. 核心概念图谱`** (Interactive Visual Lab)
- **Tab 2 — `2. 核心记忆卡片`** (3D Flip Flashcards)
- **Tab 3 — `3. A4打印清单`** (A4 Printable Cheat Sheet)

### 3. Module Specifications

#### Module 1: Interactive Visual Lab
Pick the visual engine that matches the discipline:
- **Quantitative / Geometric topics** (math functions, conic sections, trig waves, physics motion/circuits/optics, chemistry rate/equilibrium curves, economics supply-demand):
  - Render on HTML5 `<canvas>` with HiDPI scaling (`devicePixelRatio`).
  - Draw clean gridlines, labeled axes, dashed reference curves (e.g., baseline standard forms), a bold active curve, and highlighted characteristic points (fixed points, extrema, intercepts, foci, asymptotes).
  - Provide interactive parameter slider(s) (`<input type="range">`) + quick preset buttons (e.g., `a = 0.5`, `a = 2`, `α = -1, 0.5, 1, 2`), updating live readout badges for formula, domain/range, monotonicity/parity, and governing laws.
  - Guard mathematical singularities and discontinuities (`penDown = false` when `!Number.isFinite(y)` or across vertical asymptotes; skip invalid parameters like log/exp base `a = 1`).
- **Conceptual / Descriptive topics** (history timelines, biology processes/organelles, geography systems, literature/grammar structures):
  - Build an interactive explorer—clickable diagram/process nodes, timeline scrubber, or side-by-side comparison matrix with category filters and an instant detail inspector panel.

#### Module 2: 3D Flip Flashcards (20–25 Cards Default)
- **Content breadth**: systematically cover (1) core definitions & domain constraints, (2) formulas / theorems / laws, (3) graph / structural rules, (4) problem-solving shortcuts & comparison tricks, and (5) high-frequency exam pitfalls & counterexamples.
- **Interactions**:
  - Category filter pills (`全部` + 3–5 sub-topic categories) updating the active deck and progress badge (`当前第 k / N 张`).
  - Smooth CSS 3D card flip (`transform-style: preserve-3d`, `backface-visibility: hidden`) on card click/tap: front shows category tag + question + optional toggleable mnemonic/hint (`💡 查看提示/口诀`); back shows structured answer + key takeaway / pitfall warning.
  - Previous/Next buttons, keyboard shortcuts (`ArrowLeft`/`ArrowRight` to navigate, `Space`/`Enter` to flip), and mobile touch swipe (`touchstart`/`touchend` horizontal swipe).
  - Never write abbreviated or placeholder cards—author every card with concrete, accurate subject content.

#### Module 3: A4 Printable Cheat Sheet
- Include a prominent `"🖨️ 一键打印 / 导出 PDF"` button invoking `window.print()`, plus a brief subtitle noting that choosing "Save as PDF / 另存为 PDF" exports a clean handout.
- Organize all core formulas, property comparison tables, and exam pitfall checklists into crisp thematic blocks on screen.
- Define dedicated `@media print` CSS rules:
  - Hide top header/tabs, interactive sliders, action buttons, and box shadows (`.no-print { display: none !important; }`).
  - Format the sheet for A4 paper (`@page { size: A4 portrait; margin: 12mm; }`) using a clean 2-column grid/masonry layout (full-width for wide comparison tables) with `break-inside: avoid; page-break-inside: avoid;` on every knowledge block and table so items never split awkwardly across pages.

## Critical Gotchas

- **Offline Math Typography (No Raw LaTeX)**: Because MathJax/KaTeX CDNs are forbidden, **never** leave raw `$...$`, `$$...$$`, `\frac`, or `\sqrt` syntax in HTML or JS strings. Use semantic HTML `<sup>`/`<sub>`, clean CSS inline fractions (`.frac > .num + .den`), and Unicode math symbols (`x²`, `aˣ`, `logₐx`, `xᵅ`, `√`, `π`, `θ`, `α`, `β`, `Δ`, `≥`, `≤`, `≠`, `≈`, `∈`, `⊆`, `ℝ`, `ℤ`, `∞`, `±`, `⇒`, `⇔`). In `<canvas>` labels, use Unicode superscripts/subscripts (`y = 2ˣ`, `y = log₂x`).
- **Mobile Viewport & Touch Ergonomics**: Always include `<meta name="viewport" content="width=device-width, initial-scale=1.0">` and keep interactive controls at comfortable touch sizes (`min-height: 38px`).
- **Resize & Hidden-Canvas Safety**: Re-measure `canvas.getBoundingClientRect()` on both `window.resize` and tab activation (if a user switches back to Tab 1 after resizing while Tab 1 was `display: none`, redraw immediately).
- **Mobile Chat-App Sharing Tip**: When the user plans to share the `.html` file via WeChat/QQ or asks why WeChat cannot open it directly in a browser, briefly mention saving the file to phone storage / Files (`保存到手机` or iOS `存储到“文件”`) and opening it from the system File Manager / Safari.
