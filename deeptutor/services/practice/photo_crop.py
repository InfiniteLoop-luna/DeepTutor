"""ROI-zoomed calibrated grid grounding and surgical ink-edge crop refinement for worksheet photos."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import logging
import re
from threading import Lock
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from deeptutor.utils.json_parser import parse_json_response

_logger = logging.getLogger(__name__)

_FIGURE_HINT_RE = re.compile(
    r"如图|图\s*[甲乙丙丁1-9一二三四]|右图|左图|下图|上图|图像|图象|示意图|电路图|光路图|装置图|见原卷|"
    r"\b(?:figure|diagram|graph|shown\s+in|illustrated)\b",
    re.IGNORECASE,
)

_OCR_LOCK = Lock()
_OCR_ENGINE: Any = False

_GRID_GROUNDING_PROMPT = """This zoomed worksheet region has a calibrated 0-1000 coordinate grid:
- Vertical RED lines mark X (left/right) labeled 100..900 at top & bottom (minor lines every 50).
- Horizontal BLUE lines mark Y (top/bottom) labeled 100..900 at left & right (minor lines every 50).
- Interior yellow badges show 'X,Y' at (200,200), (400,200), etc.

For each listed question, read exact [left, top, right, bottom] (integers 0-1000 from the RED X and BLUE Y grid numbers):
1. figure_bbox: The COMPLETE printed diagram / illustration / multi-panel graphs for this question (include all sub-graphs, axis labels, point labels, and option graphs A/B/C/D when options are figures). Even if student handwriting or force arrows overlap the printed diagram, STILL return the full printed diagram box! Return null ONLY if the question has no diagram at all.
2. answer_bbox: The student's handwritten calculation / equations / free-body work block for this question (exclude isolated single circled option letters when there is no separate calculation block, and never return empty paper). Return null if none.

Questions on this page:
{q_list}

Return ONLY compact JSON on one line: {"boxes":[{"index":0,"figure_bbox":[l,t,r,b],"answer_bbox":[l,t,r,b]}]}"""


def _get_ocr_engine() -> Any | None:
    global _OCR_ENGINE
    if _OCR_ENGINE is not False:
        return _OCR_ENGINE
    with _OCR_LOCK:
        if _OCR_ENGINE is not False:
            return _OCR_ENGINE
        try:
            from rapidocr_onnxruntime import RapidOCR

            _OCR_ENGINE = RapidOCR(intra_op_num_threads=2, inter_op_num_threads=1)
        except Exception:
            _logger.debug("RapidOCR unavailable for photo crop refinement", exc_info=True)
            _OCR_ENGINE = None
    return _OCR_ENGINE


def _valid_box(box: object) -> list[int] | None:
    if not isinstance(box, (list, tuple)) or len(box) != 4:
        return None
    try:
        vals = [int(round(float(v))) for v in box]
    except (TypeError, ValueError):
        return None
    l, t, r, b = [max(0, min(1000, v)) for v in vals]
    if r - l < 10 or b - t < 10:
        return None
    return [l, t, r, b]


def question_mentions_figure(record: dict) -> bool:
    stem = str(record.get("question") or "")
    if _FIGURE_HINT_RE.search(stem):
        return True
    opts = record.get("options")
    if isinstance(opts, dict):
        if opts and all(not str(v or "").strip() for v in opts.values()):
            return True
        for val in opts.values():
            if _FIGURE_HINT_RE.search(str(val or "")):
                return True
    return False


def detect_content_roi(img_np: Any) -> tuple[int, int, int, int, list[tuple[float, float, float, float, str]]]:
    """Locate the active content region and OCR text boxes on a photographed page."""
    h, w = img_np.shape[:2]
    engine = _get_ocr_engine()
    if engine is None:
        return 0, 0, w, h, []
    try:
        res, _ = engine(img_np)
    except Exception:
        _logger.debug("RapidOCR detection failed during crop grounding", exc_info=True)
        return 0, 0, w, h, []
    boxes: list[tuple[float, float, float, float, str]] = []
    if res:
        for poly, txt, score in res:
            try:
                if float(score) < 0.4:
                    continue
                xs = [float(p[0]) for p in poly]
                ys = [float(p[1]) for p in poly]
                boxes.append((min(xs), min(ys), max(xs), max(ys), str(txt)))
            except Exception:
                continue
    if not boxes:
        return 0, 0, w, h, []
    long_boxes = [b for b in boxes if len(b[4].strip()) >= 5 and (b[2] - b[0]) > w * 0.04] or boxes
    x0 = max(0, int(min(b[0] for b in long_boxes) - w * 0.08))
    y0 = max(0, int(min(b[1] for b in long_boxes) - h * 0.06))
    x1 = min(w, int(max(b[2] for b in long_boxes) + w * 0.18))
    y1 = min(h, int(max(b[3] for b in long_boxes) + h * 0.15))
    if x1 - x0 < w * 0.2 or y1 - y0 < h * 0.2:
        return 0, 0, w, h, boxes
    return x0, y0, x1, y1, boxes


def render_calibrated_grid_jpeg(roi_pil: Image.Image) -> str:
    """Overlay a readable 0-1000 red/blue coordinate grid onto a cropped ROI image."""
    w, h = roi_pil.size
    scale = min(1.0, 1500 / max(w, h))
    if scale < 1.0:
        roi_pil = roi_pil.resize((round(w * scale), round(h * scale)), Image.Resampling.LANCZOS)
    w, h = roi_pil.size
    overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    try:
        font = ImageFont.load_default(size=max(16, round(min(w, h) * 0.022)))
        small_font = ImageFont.load_default(size=max(13, round(min(w, h) * 0.017)))
    except TypeError:  # pragma: no cover - older Pillow fallback
        font = ImageFont.load_default()
        small_font = font

    for g in range(50, 1000, 50):
        x = round(g * w / 1000)
        y = round(g * h / 1000)
        major = g % 100 == 0
        draw.line([(x, 0), (x, h)], fill=(220, 30, 30, 145 if major else 65), width=2 if major else 1)
        draw.line([(0, y), (w, y)], fill=(25, 90, 230, 145 if major else 65), width=2 if major else 1)

    for gx in range(100, 1000, 100):
        x = round(gx * w / 1000)
        for yy in (4, max(4, h - 28)):
            lbl = str(gx)
            bb = draw.textbbox((0, 0), lbl, font=font)
            tw, th = bb[2] - bb[0], bb[3] - bb[1]
            draw.rectangle(
                [x - tw // 2 - 3, yy, x + tw // 2 + 3, yy + th + 4],
                fill=(255, 255, 255, 235),
                outline=(220, 30, 30, 200),
            )
            draw.text((x - tw // 2, yy + 1), lbl, fill=(200, 15, 15, 255), font=font)

    for gy in range(100, 1000, 100):
        y = round(gy * h / 1000)
        for xx in (4, max(4, w - 46)):
            lbl = str(gy)
            bb = draw.textbbox((0, 0), lbl, font=font)
            tw, th = bb[2] - bb[0], bb[3] - bb[1]
            draw.rectangle(
                [xx, y - th // 2 - 2, xx + tw + 6, y + th // 2 + 3],
                fill=(255, 255, 255, 235),
                outline=(25, 90, 230, 200),
            )
            draw.text((xx + 3, y - th // 2), lbl, fill=(15, 65, 210, 255), font=font)

    for gx in (200, 400, 600, 800):
        for gy in (200, 400, 600, 800):
            x, y = round(gx * w / 1000), round(gy * h / 1000)
            lbl = f"{gx},{gy}"
            bb = draw.textbbox((0, 0), lbl, font=small_font)
            tw, th = bb[2] - bb[0], bb[3] - bb[1]
            draw.rectangle([x + 2, y + 2, x + tw + 6, y + th + 5], fill=(255, 255, 230, 220))
            draw.text((x + 4, y + 3), lbl, fill=(30, 30, 30, 255), font=small_font)

    comp = Image.alpha_composite(roi_pil.convert("RGBA"), overlay).convert("RGB")
    buf = io.BytesIO()
    comp.save(buf, format="JPEG", quality=85)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _ink_mask_without_rules(patch_rgb: Any) -> Any:
    """Binary dark-ink mask with horizontal notebook ruling lines removed."""
    import cv2
    import numpy as np

    gray = cv2.cvtColor(patch_rgb, cv2.COLOR_RGB2GRAY)
    bw = cv2.adaptiveThreshold(
        gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 35, 16
    )
    # Mask out large dark desk/background borders outside the bright paper sheet.
    local_mean = cv2.blur(gray, (41, 41))
    bw[local_mean < 75] = 0
    horiz_w = max(120, round(patch_rgb.shape[1] * 0.88))
    horiz_k = cv2.getStructuringElement(cv2.MORPH_RECT, (horiz_w, 1))
    horiz_lines = cv2.morphologyEx(bw, cv2.MORPH_OPEN, horiz_k)
    return cv2.subtract(bw, cv2.dilate(horiz_lines, np.ones((2, 2), np.uint8)))


def refine_figure_box_cv(
    img_np: Any,
    box_1000: list[int],
    ocr_boxes: list[tuple[float, float, float, float, str]],
) -> list[int]:
    """Snap a grounded diagram box to complete connected diagram strokes while excluding stem prose."""
    try:
        import cv2
        import numpy as np
    except Exception:  # pragma: no cover
        return box_1000

    h, w = img_np.shape[:2]
    x0 = max(0, round(box_1000[0] * w / 1000))
    y0 = max(0, round(box_1000[1] * h / 1000))
    x1 = min(w, round(box_1000[2] * w / 1000))
    y1 = min(h, round(box_1000[3] * h / 1000))
    bw_px, bh_px = x1 - x0, y1 - y0
    if bw_px < 20 or bh_px < 20:
        return box_1000

    pad_x = max(20, round(bw_px * 0.14))
    pad_y = max(18, round(bh_px * 0.12))
    sx0, sy0 = max(0, x0 - pad_x), max(0, y0 - pad_y)
    sx1, sy1 = min(w, x1 + pad_x), min(h, y1 + pad_y)
    patch = img_np[sy0:sy1, sx0:sx1]
    ph, pw = patch.shape[:2]
    if ph < 16 or pw < 16:
        return box_1000

    bw = _ink_mask_without_rules(patch)

    # Mask out printed prose lines so morphological closing never climbs into stem/option text.
    for bx0, by0, bx1, by1, txt in ocr_boxes:
        clean_t = txt.strip()
        by_mid = (by0 + by1) / 2.0
        outside_core_y = by_mid < y0 + bh_px * 0.06 or by_mid > y1 - bh_px * 0.06
        extends_into_stem = bx0 < x0 - 24 and (bx1 - bx0) > bw_px * 0.45
        if len(clean_t) >= 5 or (len(clean_t) >= 3 and (outside_core_y or extends_into_stem)):
            lx0 = max(0, int(bx0) - sx0 - 3)
            ly0 = max(0, int(by0) - sy0 - 2)
            lx1 = min(pw, int(bx1) - sx0 + 3)
            ly1 = min(ph, int(by1) - sy0 + 2)
            if lx0 < lx1 and ly0 < ly1:
                bw[ly0:ly1, lx0:lx1] = 0

    closed = cv2.morphologyEx(bw, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5)))
    num_labels, _, stats, _ = cv2.connectedComponentsWithStats(closed)
    ix0, iy0, ix1, iy1 = x0 - sx0, y0 - sy0, x1 - sx0, y1 - sy0
    keep_xs: list[int] = []
    keep_ys: list[int] = []
    for lbl in range(1, num_labels):
        cx, cy, cw, ch, area = [int(v) for v in stats[lbl]]
        if area < 22:
            continue
        # Ignore tall thin notebook spine creases or page-edge shadow bands.
        if ch > ph * 0.72 and cw < max(20, round(pw * 0.06)):
            continue
        ov_x = min(cx + cw, ix1) - max(cx, ix0)
        ov_y = min(cy + ch, iy1) - max(cy, iy0)
        if ov_x > 0 and ov_y > 0:
            keep_xs.extend([cx, cx + cw])
            keep_ys.extend([cy, cy + ch])

    if not keep_xs:
        return box_1000

    margin = max(10, round(min(w, h) * 0.007))
    nx0 = max(0, sx0 + min(keep_xs) - margin)
    ny0 = max(0, sy0 + min(keep_ys) - margin)
    nx1 = min(w, sx0 + max(keep_xs) + margin)
    ny1 = min(h, sy0 + max(keep_ys) + margin)
    refined = [
        round(nx0 * 1000 / w),
        round(ny0 * 1000 / h),
        round(nx1 * 1000 / w),
        round(ny1 * 1000 / h),
    ]
    return _valid_box(refined) or box_1000


def has_meaningful_ink(img_np: Any, box_1000: list[int]) -> bool:
    """Return False when a proposed box lands on blank or purely ruled notebook paper."""
    try:
        import numpy as np
    except Exception:  # pragma: no cover
        return True

    h, w = img_np.shape[:2]
    x0 = max(0, round(box_1000[0] * w / 1000))
    y0 = max(0, round(box_1000[1] * h / 1000))
    x1 = min(w, round(box_1000[2] * w / 1000))
    y1 = min(h, round(box_1000[3] * h / 1000))
    if x1 - x0 < 12 or y1 - y0 < 12:
        return False
    patch = img_np[y0:y1, x0:x1]
    bw = _ink_mask_without_rules(patch)
    ink_pixels = int(np.count_nonzero(bw))
    total = max(1, patch.shape[0] * patch.shape[1])
    return ink_pixels >= 35 and (ink_pixels / total) >= 0.0025


def _map_roi_box(
    box: object,
    rx0: int,
    ry0: int,
    rw: int,
    rh: int,
    full_w: int,
    full_h: int,
) -> list[int] | None:
    valid = _valid_box(box)
    if valid is None:
        return None
    mapped = [
        round((rx0 + valid[0] * rw / 1000) * 1000 / full_w),
        round((ry0 + valid[1] * rh / 1000) * 1000 / full_h),
        round((rx0 + valid[2] * rw / 1000) * 1000 / full_w),
        round((ry0 + valid[3] * rh / 1000) * 1000 / full_h),
    ]
    return _valid_box(mapped)


def refine_mistake_page_crops(
    page: Any,
    records: list[dict],
    client: Any,
    timeout: float,
    *,
    budgets: tuple[int | None, ...] = (32768, 16384, None),
) -> list[dict]:
    """Refine ``figure_bbox`` and ``answer_bbox`` via ROI-zoomed grid grounding + CV ink snapping."""
    if not records or client is None:
        return records
    if min(page.rect.width, page.rect.height) < 350:
        return records
    needs_grounding = any(
        question_mentions_figure(rec)
        or _valid_box(rec.get("figure_bbox")) is not None
        or _valid_box(rec.get("answer_bbox")) is not None
        for rec in records
    )
    if not needs_grounding:
        return records

    try:
        import numpy as np
        import pymupdf

        dim = max(page.rect.width, page.rect.height)
        render_scale = min(2.0, 2000 / dim) if dim > 0 else 1.0
        pix = page.get_pixmap(matrix=pymupdf.Matrix(render_scale, render_scale), alpha=False)
        full_pil = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
        full_np = np.array(full_pil)
        full_h, full_w = full_np.shape[:2]
        rx0, ry0, rx1, ry1, ocr_boxes = detect_content_roi(full_np)
        rw, rh = rx1 - rx0, ry1 - ry0
        b64 = render_calibrated_grid_jpeg(full_pil.crop((rx0, ry0, rx1, ry1)))
    except Exception:
        _logger.debug("Failed to prepare calibrated grid image for crop refinement", exc_info=True)
        return records

    q_summary = json.dumps(
        [
            {
                "index": idx,
                "number": str(rec.get("number") or ""),
                "stem": str(rec.get("question") or "")[:120],
                "options": rec.get("options") if isinstance(rec.get("options"), dict) else {},
            }
            for idx, rec in enumerate(records)
        ],
        ensure_ascii=False,
    )
    prompt = _GRID_GROUNDING_PROMPT.replace("{q_list}", q_summary)

    parsed_boxes: list[dict] | None = None
    step_timeout = max(15.0, min(180.0, timeout))
    for budget in budgets:
        extra = {} if budget is None else {"max_tokens": budget}
        try:
            raw = asyncio.run(
                asyncio.wait_for(
                    client.complete(
                        prompt,
                        system_prompt="Return compact JSON only.",
                        image_data=b64,
                        image_mime_type="image/jpeg",
                        image_filename=f"grid-page-{page.number + 1}.jpg",
                        temperature=0.1,
                        max_retries=0,
                        allow_image_fallback=False,
                        **extra,
                    ),
                    timeout=step_timeout,
                )
            )
        except Exception as exc:
            msg = str(exc).lower()
            if budget is not None and any(
                k in msg for k in ("max_tokens", "max_output_tokens", "max_completion_tokens", "too large", "out of range")
            ):
                continue
            _logger.debug("Grid grounding VLM call failed on page %d", page.number + 1, exc_info=True)
            break
        obj = parse_json_response(raw or "", fallback=None)
        if isinstance(obj, dict) and isinstance(obj.get("boxes"), list):
            parsed_boxes = [item for item in obj["boxes"] if isinstance(item, dict)]
            break

    by_index: dict[int, dict] = {}
    if parsed_boxes is not None:
        for item in parsed_boxes:
            idx = item.get("index")
            if isinstance(idx, int) and 0 <= idx < len(records):
                by_index[idx] = item

    for idx, rec in enumerate(records):
        grounded = by_index.get(idx)
        # Figure bbox: prefer grounded ROI box if available, otherwise refine Stage-1 figure_bbox.
        fig_box: list[int] | None = None
        if grounded is not None:
            if grounded.get("figure_bbox") is None:
                fig_box = None
            else:
                fig_box = _map_roi_box(grounded.get("figure_bbox"), rx0, ry0, rw, rh, full_w, full_h)
        if fig_box is None and grounded is None:
            fig_box = _valid_box(rec.get("figure_bbox"))
        if fig_box is not None:
            fig_box = refine_figure_box_cv(full_np, fig_box, ocr_boxes)
            if not has_meaningful_ink(full_np, fig_box):
                fig_box = None
        rec["figure_bbox"] = fig_box

        # Answer bbox: prefer grounded ROI box if available, otherwise validate Stage-1 answer_bbox.
        ans_box: list[int] | None = None
        if grounded is not None:
            if grounded.get("answer_bbox") is None:
                ans_box = None
            else:
                ans_box = _map_roi_box(grounded.get("answer_bbox"), rx0, ry0, rw, rh, full_w, full_h)
        else:
            ans_box = _valid_box(rec.get("answer_bbox"))
        if ans_box is not None and not has_meaningful_ink(full_np, ans_box):
            ans_box = None
        rec["answer_bbox"] = ans_box

    return records
