"""2D vector-drawing clustering and embedded figure matching for native digital PDFs."""

from __future__ import annotations

from dataclasses import dataclass
import logging
import re
from typing import Any

_logger = logging.getLogger(__name__)

_ANSWER_HEADER_RE = re.compile(
    r"^\s*(?:附\s*[:：]?\s*)?(?:参考答案|标准答案|答案\s*(?:与|及|和)?\s*(?:试题)?(?:解析|解答|详解)|答案解析)\s*$"
)
_INLINE_SOL_RE = re.compile(
    r"^\s*(?:[【\[](?:参考答案|答案|解析|解答|分析|详解|点评)[】\]]|(?:参考答案|答案|解析|解答)\s*[:：])"
)
_HEADING_RE = re.compile(
    r"^(?:[【\[]?(?:例题|例|练习|变式|真题)\s*[1-9]\d{0,2}\s*[】\]]?[.．、:：]?"
    r"|(?:[（(\[【]\s*(?:多选|单选|不定项|判断|填空|解答|选做)\s*[）)\]】]\s*)?"
    r"(?:[1-9]\d{0,2}(?:\.(?=\s+|$|[^\d])|[．、)）])|第\s*[1-9]\d{0,2}\s*题[.．、:：]?))\s*"
)
_OPTION_PROSE_RE = re.compile(r"^[A-J][.．、]\s*\S{2,}")
_SHORT_FIG_LABEL_RE = re.compile(
    r"^(?:图\s*[甲乙丙丁1-9一二三四a-dA-D](?:\s*[-—]\s*\d+)?|[甲乙丙丁]|"
    r"[(\[（][a-dA-D1-4甲乙丙丁][)\]）]|[A-D][.．]?|"
    r"[A-Za-z0-9°′'/\-+*=()（）·Δθωαβγμρλ\s]{1,8})$"
)


@dataclass(slots=True)
class NativePdfFigure:
    """A 2D local diagram (vector cluster or embedded image) on a native PDF page."""

    rect: tuple[float, float, float, float]
    crop_1000: list[int]
    kind: str  # "vector" | "bitmap"


def _rect_area(r: tuple[float, float, float, float]) -> float:
    return max(0.0, r[2] - r[0]) * max(0.0, r[3] - r[1])


def _rect_inter(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    return ix * iy


def _rect_union(
    a: tuple[float, float, float, float], b: tuple[float, float, float, float]
) -> tuple[float, float, float, float]:
    return (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))


def _extract_2d_text_lines(page: Any) -> list[tuple[float, float, float, float, str]]:
    """Group PDF words into 2D positioned text lines ``(x0, y0, x1, y1, text)``."""
    words = page.get_text("words") or []
    grouped: dict[tuple[int, int], list[Any]] = {}
    for w in words:
        if len(w) < 8:
            continue
        key = (int(w[5]), int(w[6]))
        grouped.setdefault(key, []).append(w)
    lines: list[tuple[float, float, float, float, str]] = []
    for items in grouped.values():
        items.sort(key=lambda it: (int(it[7]), float(it[0])))
        txt = " ".join(str(it[4]).strip() for it in items if str(it[4]).strip()).strip()
        if not txt:
            continue
        x0 = min(float(it[0]) for it in items)
        y0 = min(float(it[1]) for it in items)
        x1 = max(float(it[2]) for it in items)
        y1 = max(float(it[3]) for it in items)
        lines.append((x0, y0, x1, y1, txt))
    lines.sort(key=lambda ln: (ln[1], ln[0]))
    return lines


def _is_long_prose_line(text: str) -> bool:
    clean = text.strip()
    if not clean:
        return False
    if _HEADING_RE.match(clean) or _OPTION_PROSE_RE.match(clean) or _INLINE_SOL_RE.match(clean):
        return True
    no_space = re.sub(r"\s+", "", clean)
    return len(no_space) >= 9


def extract_native_page_figures(page: Any) -> list[NativePdfFigure]:
    """Detect 2D vector diagrams and standalone embedded figure images on a native PDF page."""
    if getattr(page, "rotation", 0):
        return []
    page_rect = page.rect
    pw, ph = float(page_rect.width or 0), float(page_rect.height or 0)
    if pw < 150.0 or ph < 150.0:
        return []

    text_lines = _extract_2d_text_lines(page)
    if not text_lines:
        # Pure scanned image page without native text spans; handled by photo/layout path instead.
        return []

    prose_lines = [ln for ln in text_lines if _is_long_prose_line(ln[4])]
    raw: list[tuple[tuple[float, float, float, float], str]] = []

    # 1. Clustered 2D vector drawings (straight-line geometry, physics pulleys/circuits, function plots).
    if hasattr(page, "cluster_drawings"):
        try:
            for crect in page.cluster_drawings(x_tolerance=10, y_tolerance=8) or []:
                clipped = crect & page_rect
                w, h = float(clipped.width), float(clipped.height)
                if w < 40.0 or h < 34.0 or (w * h) < 2000.0:
                    continue
                if w > pw * 0.88 and h > ph * 0.78:
                    continue
                if not 0.14 <= (w / max(1.0, h)) <= 7.5:
                    continue
                r_tup = (float(clipped.x0), float(clipped.y0), float(clipped.x1), float(clipped.y1))
                # Skip decorative callout frames or text tables enclosing >= 3 prose lines.
                enclosed_prose = sum(
                    1
                    for lx0, ly0, lx1, ly1, _ in prose_lines
                    if r_tup[0] - 4 <= (lx0 + lx1) / 2 <= r_tup[2] + 4
                    and r_tup[1] - 2 <= (ly0 + ly1) / 2 <= r_tup[3] + 2
                )
                if enclosed_prose >= 3:
                    continue
                raw.append((r_tup, "vector"))
        except Exception:
            _logger.debug("cluster_drawings failed on PDF page %d", page.number + 1, exc_info=True)

    # 2. Standalone embedded raster diagrams (strictly larger than inline MathType/WMF equations).
    try:
        for info in page.get_image_info() or []:
            bbox = info.get("bbox")
            if not bbox or len(bbox) != 4:
                continue
            x0 = max(0.0, float(bbox[0]))
            y0 = max(0.0, float(bbox[1]))
            x1 = min(pw, float(bbox[2]))
            y1 = min(ph, float(bbox[3]))
            w, h = x1 - x0, y1 - y0
            if w < 48.0 or h < 42.0 or (w * h) < 2400.0:
                continue
            if w > pw * 0.88 and h > ph * 0.80:
                continue
            raw.append(((x0, y0, x1, y1), "bitmap"))
    except Exception:
        _logger.debug("get_image_info failed on PDF page %d", page.number + 1, exc_info=True)

    if not raw:
        return []

    # 3. Merge overlapping or side-by-side sibling sub-figures (e.g. 图甲 + 图乙).
    merged: list[tuple[tuple[float, float, float, float], str]] = []
    for rect, kind in sorted(raw, key=lambda it: (it[0][1], it[0][0])):
        changed = False
        for i, (mrect, mkind) in enumerate(merged):
            inter = _rect_inter(rect, mrect)
            min_a = max(1.0, min(_rect_area(rect), _rect_area(mrect)))
            ov_y = min(rect[3], mrect[3]) - max(rect[1], mrect[1])
            min_h = max(1.0, min(rect[3] - rect[1], mrect[3] - mrect[1]))
            h_gap = max(0.0, max(rect[0], mrect[0]) - min(rect[2], mrect[2]))
            union_cand = _rect_union(rect, mrect)
            prose_between = any(
                _rect_inter(union_cand, (lx0, ly0, lx1, ly1)) > 20.0
                for lx0, ly0, lx1, ly1, _ in prose_lines
            )
            if (
                inter / min_a >= 0.25
                or (
                    ov_y / min_h >= 0.55
                    and h_gap <= 32.0
                    and (union_cand[2] - union_cand[0]) <= pw * 0.84
                    and not prose_between
                )
            ):
                merged[i] = (union_cand, "bitmap" if "bitmap" in (kind, mkind) else "vector")
                changed = True
                break
        if not changed:
            merged.append((rect, kind))

    # 4. Absorb touching/nearby short vertex, axis, and sub-figure labels (A, B, O, x, y, M, 图1).
    figures: list[NativePdfFigure] = []
    for rect, kind in merged:
        rx0, ry0, rx1, ry1 = rect
        for lx0, ly0, lx1, ly1, txt in text_lines:
            clean = txt.strip()
            if _is_long_prose_line(clean):
                continue
            no_sp = re.sub(r"\s+", "", clean)
            if not (1 <= len(no_sp) <= 8 and _SHORT_FIG_LABEL_RE.match(clean)):
                continue
            if (lx1 - lx0) > max(75.0, (rx1 - rx0) * 0.75):
                continue
            h_gap = max(0.0, max(rx0, lx0) - min(rx1, lx1))
            v_gap = max(0.0, max(ry0, ly0) - min(ry1, ly1))
            if h_gap <= 12.0 and v_gap <= 12.0:
                rx0, ry0, rx1, ry1 = min(rx0, lx0), min(ry0, ly0), max(rx1, lx1), max(ry1, ly1)

        # Add 5pt breathing padding while avoiding adjacent prose lines.
        pad = 5.0
        px0 = max(0.0, rx0 - pad)
        py0 = max(0.0, ry0 - pad)
        px1 = min(pw, rx1 + pad)
        py1 = min(ph, ry1 + pad)
        for lx0, ly0, lx1, ly1, _ in prose_lines:
            if min(px1, lx1) - max(px0, lx0) <= 4.0:
                continue
            if ly1 <= ry0 + 2.0 and py0 < ly1 + 1.0:
                py0 = min(ry0, max(py0, ly1 + 1.0))
            elif ly0 >= ry1 - 2.0 and py1 > ly0 - 1.0:
                py1 = max(ry1, min(py1, ly0 - 1.0))

        crop = [
            max(0, min(1000, round(px0 * 1000.0 / pw))),
            max(0, min(1000, round(py0 * 1000.0 / ph))),
            max(0, min(1000, round(px1 * 1000.0 / pw))),
            max(0, min(1000, round(py1 * 1000.0 / ph))),
        ]
        if crop[2] - crop[0] >= 12 and crop[3] - crop[1] >= 12:
            figures.append(NativePdfFigure(rect=(px0, py0, px1, py1), crop_1000=crop, kind=kind))

    return figures


def attach_native_figures_to_questions(
    questions: list[dict],
    page_figures: dict[int, list[NativePdfFigure]],
    page_text_lines: dict[int, tuple[float, float, list[tuple[float, float, float, float, str]]]],
) -> int:
    """Bind detected 2D native PDF figures to questions on the same page and column."""
    if not questions or not page_figures:
        return 0

    by_page: dict[int, list[dict]] = {}
    for q in questions:
        by_page.setdefault(int(q["page"]), []).append(q)

    attached_count = 0
    for page_no, figs in page_figures.items():
        page_qs = by_page.get(page_no)
        meta = page_text_lines.get(page_no)
        if not page_qs or not figs or not meta:
            continue
        pw, ph, tlines = meta

        # Detect if an answer key section starts mid-page so answer figures aren't bound to stems.
        answer_cutoff_y = ph + 10.0
        for _, ly0, _, _, txt in tlines:
            if _ANSWER_HEADER_RE.match(txt.strip()):
                answer_cutoff_y = min(answer_cutoff_y, ly0)
                break

        # Locate each question's 2D anchor (col, y_start, inline_solution_y) on this page.
        q_anchors: list[tuple[int, float]] = []
        used_line_idxs: set[int] = set()
        for q in page_qs:
            num = str(q.get("number") or "").strip()
            stem_key = re.sub(r"[\s$\\\W_]+", "", str(q.get("question") or ""))[:8]
            num_pat = (
                re.compile(
                    rf"^(?:[（(\[【][^）)】\]]+[）)】\]]\s*)?(?:{re.escape(num)}[.．、)）]|第\s*{re.escape(num)}\s*题)"
                )
                if num
                else None
            )
            found_anchor: tuple[int, float] | None = None
            for l_idx, (lx0, ly0, _, _, txt) in enumerate(tlines):
                if l_idx in used_line_idxs or ly0 >= answer_cutoff_y:
                    continue
                clean = txt.strip()
                if (num_pat and num_pat.match(clean)) or (
                    len(stem_key) >= 4 and stem_key[:5] in re.sub(r"[\W_]+", "", clean)
                ):
                    col = 1 if (pw > ph * 1.12 and lx0 >= pw * 0.48) else 0
                    found_anchor = (col, ly0)
                    used_line_idxs.add(l_idx)
                    break
            if found_anchor is None:
                prev_y = q_anchors[-1][1] + 24.0 if q_anchors else 30.0
                found_anchor = (0, min(ph - 20.0, prev_y))
            q_anchors.append(found_anchor)

        two_col = any(col == 1 for col, _ in q_anchors)
        q_intervals: list[tuple[int, float, float]] = []
        for idx, (col, y_start) in enumerate(q_anchors):
            next_y = answer_cutoff_y
            for j in range(idx + 1, len(q_anchors)):
                if q_anchors[j][0] == col and q_anchors[j][1] >= y_start:
                    next_y = min(next_y, q_anchors[j][1])
                    break
            # Also stop before any inline 【答案】 / 【解析】 inside this question's band.
            for lx0, ly0, _, _, txt in tlines:
                lcol = 1 if (two_col and lx0 >= pw * 0.48) else 0
                if lcol == col and y_start + 2.0 < ly0 < next_y and _INLINE_SOL_RE.match(txt.strip()):
                    next_y = min(next_y, ly0)
                    break
            q_intervals.append((col, y_start, next_y))

        matched_crops: list[list[list[int]]] = [[] for _ in page_qs]
        for fig in figs:
            fx0, fy0, fx1, fy1 = fig.rect
            fmid_y = (fy0 + fy1) / 2.0
            if fmid_y >= answer_cutoff_y:
                continue
            fcol = 1 if (two_col and fx0 >= pw * 0.48) else 0
            best_q: int | None = None
            best_score = 1e9
            for idx, (col, y_start, y_end) in enumerate(q_intervals):
                if col != fcol:
                    continue
                if y_start - 16.0 <= fmid_y <= y_end + 6.0 or (
                    fy0 <= y_end - 4.0 and fy1 >= y_start - 8.0
                ):
                    dist = 0.0 if y_start - 8.0 <= fmid_y <= y_end else abs(fmid_y - y_start)
                    if dist < best_score:
                        best_score = dist
                        best_q = idx
            if best_q is not None:
                matched_crops[best_q].append(fig.crop_1000)

        for q, crops in zip(page_qs, matched_crops, strict=True):
            if not crops or q.get("figure_crop") is not None:
                continue
            if "![Original PDF question](" in str(q.get("question") or ""):
                continue
            q["figure_crop"] = [
                min(c[0] for c in crops),
                min(c[1] for c in crops),
                max(c[2] for c in crops),
                max(c[3] for c in crops),
            ]
            attached_count += 1

    return attached_count
