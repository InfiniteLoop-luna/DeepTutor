"""ONNX layout proposal + Set-of-Mark (SoM) grounding and ink-edge crop refinement for worksheet photos."""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Mapping
from dataclasses import dataclass
import io
import json
import logging
import os
from pathlib import Path
import re
from threading import Lock
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from deeptutor.utils.json_parser import parse_json_response

_logger = logging.getLogger(__name__)

_FIGURE_HINT_RE = re.compile(
    r"如图|图\s*[甲乙丙丁1-9一二三四a-dA-D]|右图|左图|下图|上图|图像|图象|示意图|电路图|光路图|装置图|见原卷|"
    r"\b(?:figure|diagram|graph|shown\s+in|illustrated)\b",
    re.IGNORECASE,
)
_SHORT_LABEL_RE = re.compile(
    r"^(?:图\s*[甲乙丙丁1-9一二三四a-dA-D]|[甲乙丙丁]|[(\[（][a-dA-D1-4甲乙丙丁][)\]）]|"
    r"[A-Da-dOxyvtFmgMNPRQklL0-9°′'/\-+=·\s]{1,6})$"
)
_NON_CAPTION_CJK_RE = re.compile(r"(?![图甲乙丙丁])[\u4e00-\u9fff]")
_PROSE_PREFIX_RE = re.compile(r"^(?:[1-9]\d?\s*[.．、)）]|[A-D]\s*[.．、)）]|【(?:答案|解析|解答|分析)】)")

_OCR_LOCK = Lock()
_OCR_ENGINE: Any = False

_LAYOUT_LOCK = Lock()
_LAYOUT_ENGINE: Any = False

_FIGURE_LAYOUT_CLASSES = frozenset({"image", "chart", "figure"})
_CAPTION_LAYOUT_CLASSES = frozenset({"figure_title", "figure_caption"})

_SOM_GRID_GROUNDING_PROMPT = """This zoomed worksheet region has a calibrated 0-1000 coordinate grid AND green candidate boxes F1..Fn detected by a document layout model:
- Green boxes F1, F2, ... mark candidate visual regions (ROI 0-1000 coordinates listed below).
- Vertical RED lines mark X (100..900) and horizontal BLUE lines mark Y (100..900) as a fallback coordinate grid.

Detected visual candidates on this ROI:
{candidates_text}

For each listed question, identify:
1. figure_ids: List of green box IDs (e.g. ["F1"] or ["F1","F2"]) that form this question's COMPLETE printed diagram / graphs / option figures.
   - Include ALL printed sub-parts of the same question's figure (e.g. left source/gun + right targets, multi-panel 图甲/图乙, or 4 option graphs A/B/C/D).
   - Even if student handwriting or force arrows are drawn ON TOP of a printed diagram, STILL select that printed diagram's Fk ID!
   - NEVER include Fk boxes that contain ONLY the student's freehand scratch sketches / handwritten equations on blank paper (put those in answer_bbox instead).
   - Return [] if the question has no printed diagram or no Fk matches.
2. figure_bbox: Leave null whenever figure_ids already covers the COMPLETE printed diagram! Set [left,top,right,bottom] (0-1000 from RED X / BLUE Y grid) ONLY if F1..Fn missed the printed diagram OR clipped off part of the printed diagram (such as lower balls/springs or detached sub-parts). Return null if the question has no printed diagram.
3. answer_bbox: [left,top,right,bottom] (0-1000) for the student's handwritten calculation / equations / freehand sketch block for this question (exclude isolated single circled option letters and never return blank paper). Return null if none.

Questions on this page:
{q_list}

Return ONLY compact JSON on one line: {"boxes":[{"index":0,"figure_ids":["F1"],"figure_bbox":null,"answer_bbox":[l,t,r,b]}]}"""


@dataclass(slots=True)
class VisualProposal:
    """A candidate visual diagram region detected on a worksheet page."""

    label: str
    full_box: list[int]
    roi_box: list[int]
    score: float
    source: str = "layout"
    category: str = "image"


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


def _resolve_writable_layout_model(model_type: Any) -> str | None:
    """Return an existing or writable ONNX path for ``rapid_layout`` so read-only installs work."""
    from rapid_layout.model_handler.utils import ModelProcessor
    from rapid_layout.utils.download_file import DownloadFile, DownloadFileInput

    info = ModelProcessor.model_map.get(model_type.value)
    if not isinstance(info, Mapping):
        return None
    url = str(info.get("model_dir_or_path") or "")
    sha256 = info.get("SHA256")
    if not url or not isinstance(sha256, str):
        return None
    filename = Path(url).name
    pkg_path = ModelProcessor.DEFAULT_MODEL_DIR / filename
    if pkg_path.is_file():
        return str(pkg_path)

    home = os.environ.get("DEEPTUTOR_HOME")
    cache_dirs: list[Path] = []
    if os.access(ModelProcessor.DEFAULT_MODEL_DIR, os.W_OK):
        cache_dirs.append(ModelProcessor.DEFAULT_MODEL_DIR)
    if home:
        cache_dirs.append(Path(home) / "data" / "models" / "rapid_layout")
    cache_dirs.append(Path.home() / ".cache" / "deeptutor" / "rapid_layout")

    for directory in cache_dirs:
        candidate = directory / filename
        if candidate.is_file():
            return str(candidate)
    for directory in cache_dirs:
        try:
            directory.mkdir(parents=True, exist_ok=True)
            target = directory / filename
            DownloadFile.run(
                DownloadFileInput(
                    file_url=url,
                    sha256=sha256,
                    save_path=target,
                    logger=ModelProcessor.logger,
                )
            )
            if target.is_file():
                return str(target)
        except Exception:
            _logger.debug("Could not cache layout model in %s", directory, exc_info=True)
    return None


def _get_layout_engine() -> Any | None:
    """Lazy-initialize the ONNX document layout detector (PP-DocLayout / DocLayout-YOLO)."""
    global _LAYOUT_ENGINE
    if os.environ.get("DEEPTUTOR_DISABLE_LAYOUT_MODEL", "").strip().lower() in {"1", "true", "yes"}:
        return None
    if _LAYOUT_ENGINE is not False:
        return _LAYOUT_ENGINE
    with _LAYOUT_LOCK:
        if _LAYOUT_ENGINE is not False:
            return _LAYOUT_ENGINE
        try:
            from rapid_layout import ModelType, RapidLayout, RapidLayoutInput

            preferred_name = os.environ.get("DEEPTUTOR_LAYOUT_MODEL", "pp_doc_layoutv2").strip().lower()
            candidates: list[Any] = []
            for m in (
                ModelType.PP_DOC_LAYOUTV2,
                ModelType.PP_DOC_LAYOUTV3,
                ModelType.DOCLAYOUT_DOCSTRUCTBENCH,
            ):
                if m.value == preferred_name:
                    candidates.insert(0, m)
                else:
                    candidates.append(m)

            engine = None
            for mtype in candidates:
                try:
                    onnx_path = _resolve_writable_layout_model(mtype)
                    if not onnx_path:
                        continue
                    engine = RapidLayout(
                        RapidLayoutInput(
                            model_type=mtype,
                            model_dir_or_path=onnx_path,
                            conf_thresh=0.18,
                            iou_thresh=0.45,
                        )
                    )
                    break
                except Exception:
                    _logger.debug("Layout model %s unavailable, trying next", mtype, exc_info=True)
            _LAYOUT_ENGINE = engine
        except Exception:
            _logger.debug("rapid_layout unavailable; falling back to CV/grid grounding", exc_info=True)
            _LAYOUT_ENGINE = None
    return _LAYOUT_ENGINE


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


def _box_area(box: list[int]) -> int:
    return max(0, box[2] - box[0]) * max(0, box[3] - box[1])


def _box_intersection(a: list[int], b: list[int]) -> int:
    ix = max(0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0, min(a[3], b[3]) - max(a[1], b[1]))
    return ix * iy


def _box_iou(a: list[int], b: list[int]) -> float:
    inter = _box_intersection(a, b)
    if inter <= 0:
        return 0.0
    union = _box_area(a) + _box_area(b) - inter
    return inter / max(1, union)


def _union_boxes(boxes: list[list[int]]) -> list[int]:
    return [
        min(b[0] for b in boxes),
        min(b[1] for b in boxes),
        max(b[2] for b in boxes),
        max(b[3] for b in boxes),
    ]


def question_mentions_figure(record: dict) -> bool:
    stem = str(record.get("question") or "")
    if _FIGURE_HINT_RE.search(stem):
        return True
    opts = record.get("options")
    if isinstance(opts, dict):
        if opts and all(not str(v or "").strip() or "见原卷" in str(v) for v in opts.values()):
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


def _ink_mask_without_rules(patch_rgb: Any) -> Any:
    """Binary dark-ink mask with page-spanning horizontal notebook ruling lines and dark desk removed."""
    import cv2
    import numpy as np

    ph, pw = patch_rgb.shape[:2]
    gray = cv2.cvtColor(patch_rgb, cv2.COLOR_RGB2GRAY)
    bw = cv2.adaptiveThreshold(
        gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 35, 16
    )
    local_mean = cv2.blur(gray, (41, 41))
    bw[local_mean < 75] = 0
    horiz_w = max(90, round(pw * 0.78))
    horiz_k = cv2.getStructuringElement(cv2.MORPH_RECT, (horiz_w, 1))
    horiz_lines = cv2.morphologyEx(bw, cv2.MORPH_OPEN, horiz_k)
    # Only erase horizontal rules that actually pass through the outer left OR right edge of the patch,
    # preserving closed diagram rectangles, triangle bases, and coordinate axes inside the patch.
    num_h, labels_h, stats_h, _ = cv2.connectedComponentsWithStats(horiz_lines)
    rule_mask = np.zeros_like(bw)
    for lbl in range(1, num_h):
        hx, _, hw, _, _ = [int(v) for v in stats_h[lbl]]
        if (hx <= 2 and hx + hw >= pw - 2) or hw >= round(pw * 0.96):
            rule_mask[labels_h == lbl] = 255
    if np.any(rule_mask):
        return cv2.subtract(bw, cv2.dilate(rule_mask, np.ones((2, 2), np.uint8)))
    return bw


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


def _prose_ocr_boxes_1000(
    ocr_boxes: list[tuple[float, float, float, float, str]], full_w: int, full_h: int
) -> list[tuple[list[int], str]]:
    out: list[tuple[list[int], str]] = []
    for bx0, by0, bx1, by1, txt in ocr_boxes:
        clean = txt.strip()
        if (
            len(clean) >= 6
            or (len(clean) >= 2 and bool(_NON_CAPTION_CJK_RE.search(clean)))
            or (len(clean) >= 4 and bool(_PROSE_PREFIX_RE.match(clean)))
        ):
            b = _valid_box(
                [
                    round(bx0 * 1000 / full_w),
                    round(by0 * 1000 / full_h),
                    round(bx1 * 1000 / full_w),
                    round(by1 * 1000 / full_h),
                ]
            )
            if b is not None:
                out.append((b, clean))
    return out


def _propose_cv_diagram_boxes(
    full_np: Any,
    roi_bounds: tuple[int, int, int, int],
    ocr_boxes: list[tuple[float, float, float, float, str]],
) -> list[tuple[list[int], float]]:
    """Fallback/supplemental connected-ink proposer for pure line-art figures."""
    try:
        import cv2
    except Exception:  # pragma: no cover
        return []

    full_h, full_w = full_np.shape[:2]
    rx0, ry0, rx1, ry1 = roi_bounds
    roi = full_np[ry0:ry1, rx0:rx1]
    rh, rw = roi.shape[:2]
    if rh < 40 or rw < 40:
        return []

    bw = _ink_mask_without_rules(roi)
    for bx0, by0, bx1, by1, txt in ocr_boxes:
        clean = txt.strip()
        if len(clean) >= 4 or _PROSE_PREFIX_RE.match(clean):
            lx0 = max(0, int(bx0) - rx0 - 3)
            ly0 = max(0, int(by0) - ry0 - 3)
            lx1 = min(rw, int(bx1) - rx0 + 3)
            ly1 = min(rh, int(by1) - ry0 + 3)
            if lx0 < lx1 and ly0 < ly1:
                bw[ly0:ly1, lx0:lx1] = 0

    kx = max(7, round(rw * 0.012))
    ky = max(7, round(rh * 0.012))
    closed = cv2.morphologyEx(bw, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (kx, ky)))
    num_labels, _, stats, _ = cv2.connectedComponentsWithStats(closed)
    proposals: list[tuple[list[int], float]] = []
    for lbl in range(1, num_labels):
        cx, cy, cw, ch, area = [int(v) for v in stats[lbl]]
        if area < 180 or cw < round(rw * 0.045) or ch < round(rh * 0.035):
            continue
        if cw > round(rw * 0.88) and ch > round(rh * 0.75):
            continue
        if ch > round(rh * 0.65) and cw < round(rw * 0.06):
            continue
        aspect = cw / max(1, ch)
        if not 0.16 <= aspect <= 6.5:
            continue
        b1000 = _valid_box(
            [
                round((rx0 + cx) * 1000 / full_w),
                round((ry0 + cy) * 1000 / full_h),
                round((rx0 + cx + cw) * 1000 / full_w),
                round((ry0 + cy + ch) * 1000 / full_h),
            ]
        )
        if b1000 is not None:
            proposals.append((b1000, 0.32))
    return proposals


def detect_visual_proposals(
    full_np: Any,
    roi_bounds: tuple[int, int, int, int],
    ocr_boxes: list[tuple[float, float, float, float, str]],
) -> tuple[list[VisualProposal], list[list[int]]]:
    """Detect candidate diagram boxes (F1..Fn) and caption boxes using ONNX layout + CV supplement."""
    full_h, full_w = full_np.shape[:2]
    rx0, ry0, rx1, ry1 = roi_bounds
    rw, rh = max(1, rx1 - rx0), max(1, ry1 - ry0)
    roi_np = full_np[ry0:ry1, rx0:rx1]

    raw_candidates: list[tuple[list[int], float, str, str]] = []
    caption_boxes: list[list[int]] = []

    layout_engine = _get_layout_engine()
    if layout_engine is not None and roi_np.shape[0] >= 32 and roi_np.shape[1] >= 32:
        try:
            out = layout_engine(roi_np)
            if out is not None and getattr(out, "boxes", None) is not None:
                for box, cls_name, score in zip(out.boxes, out.class_names or (), out.scores or ()):
                    cname = str(cls_name or "").strip().lower()
                    sc = float(score)
                    b1000 = _valid_box(
                        [
                            round((rx0 + float(box[0])) * 1000 / full_w),
                            round((ry0 + float(box[1])) * 1000 / full_h),
                            round((rx0 + float(box[2])) * 1000 / full_w),
                            round((ry0 + float(box[3])) * 1000 / full_h),
                        ]
                    )
                    if b1000 is None:
                        continue
                    if cname in _CAPTION_LAYOUT_CLASSES and sc >= 0.25:
                        caption_boxes.append(b1000)
                    elif cname in _FIGURE_LAYOUT_CLASSES and sc >= 0.18:
                        raw_candidates.append((b1000, sc, "layout", cname))
        except Exception:
            _logger.debug("RapidLayout inference failed on worksheet ROI", exc_info=True)

    # Supplement with CV line-art candidates only where no layout candidate already covers the region.
    if not raw_candidates:
        for cv_box, cv_sc in _propose_cv_diagram_boxes(full_np, roi_bounds, ocr_boxes):
            raw_candidates.append((cv_box, cv_sc, "cv", "figure"))

    if not raw_candidates:
        return [], caption_boxes

    prose_boxes = _prose_ocr_boxes_1000(ocr_boxes, full_w, full_h)
    prose_lefts = sorted(b[0] for b, _ in prose_boxes)
    text_left_margin = prose_lefts[len(prose_lefts) // 6] if prose_lefts else 0

    large_anchors = [
        b for b, sc, _, _ in raw_candidates if sc >= 0.5 and (b[2] - b[0]) >= 42 and (b[3] - b[1]) >= 36
    ]

    filtered: list[tuple[list[int], float, str, str]] = []
    for b, sc, src, cat in raw_candidates:
        bw_u, bh_u = b[2] - b[0], b[3] - b[1]
        area = bw_u * bh_u
        if bw_u > 900 and bh_u > 820:
            continue
        near_large_sibling = any(
            min(b[3], anc[3]) - max(b[1], anc[1]) >= min(bh_u, anc[3] - anc[1]) * 0.35
            and max(0, max(b[0], anc[0]) - min(b[2], anc[2])) <= 42
            for anc in large_anchors
            if anc is not b
        )
        if not near_large_sibling and (bw_u < 28 or bh_u < 24 or area < 1050):
            continue
        # Reject tiny red crosses / circled question numbers sitting on the far-left text margin.
        if (
            text_left_margin > 0
            and sc < 0.65
            and bw_u < 38
            and b[2] <= text_left_margin + 36
            and not near_large_sibling
        ):
            continue
        # Reject boxes mostly covered by printed prose lines.
        prose_inter = sum(_box_intersection(b, pb) for pb, _ in prose_boxes)
        if area > 0 and (prose_inter / area) >= 0.68:
            continue
        if not has_meaningful_ink(full_np, b):
            continue
        filtered.append((b, sc, src, cat))

    # Deduplicate heavily overlapping detections while keeping distinct multi-panel sub-figures separate.
    filtered.sort(key=lambda item: item[1], reverse=True)
    merged: list[tuple[list[int], float, str, str]] = []
    for b, sc, src, cat in filtered:
        absorbed = False
        for i, (mb, msc, msrc, mcat) in enumerate(merged):
            inter = _box_intersection(b, mb)
            min_area = max(1, min(_box_area(b), _box_area(mb)))
            max_area = max(1, max(_box_area(b), _box_area(mb)))
            if _box_iou(b, mb) >= 0.65 or (inter / min_area >= 0.88 and min_area / max_area >= 0.45):
                merged[i] = (_union_boxes([b, mb]), max(sc, msc), msrc, mcat)
                absorbed = True
                break
        if not absorbed:
            merged.append((b, sc, src, cat))

    merged = merged[:14]
    merged.sort(key=lambda item: (item[0][1] // 55, item[0][0]))

    proposals: list[VisualProposal] = []
    for idx, (b, sc, src, cat) in enumerate(merged, 1):
        roi_b = _valid_box(
            [
                round((b[0] * full_w / 1000 - rx0) * 1000 / rw),
                round((b[1] * full_h / 1000 - ry0) * 1000 / rh),
                round((b[2] * full_w / 1000 - rx0) * 1000 / rw),
                round((b[3] * full_h / 1000 - ry0) * 1000 / rh),
            ]
        )
        if roi_b is None:
            continue
        proposals.append(
            VisualProposal(
                label=f"F{idx}",
                full_box=b,
                roi_box=roi_b,
                score=round(sc, 3),
                source=src,
                category=cat,
            )
        )
    return proposals, caption_boxes


def refine_figure_box_cv(
    img_np: Any,
    box_1000: list[int],
    ocr_boxes: list[tuple[float, float, float, float, str]],
    *,
    pad_ratio: float = 0.12,
    pad_bottom_ratio: float | None = None,
) -> list[int]:
    """Snap a grounded diagram box to complete connected diagram strokes while excluding stem prose."""
    try:
        import cv2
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

    pad_x = max(12, round(bw_px * pad_ratio))
    pad_y_top = max(8, round(bh_px * pad_ratio))
    pad_y_bot = max(10, round(bh_px * (pad_bottom_ratio if pad_bottom_ratio is not None else pad_ratio)))
    sx0, sy0 = max(0, x0 - pad_x), max(0, y0 - pad_y_top)
    sx1, sy1 = min(w, x1 + pad_x), min(h, y1 + pad_y_bot)
    patch = img_np[sy0:sy1, sx0:sx1]
    ph, pw = patch.shape[:2]
    if ph < 16 or pw < 16:
        return box_1000

    bw = _ink_mask_without_rules(patch)

    # Mask out printed prose lines so morphological closing never climbs into stem/option text.
    for bx0, by0, bx1, by1, txt in ocr_boxes:
        clean_t = txt.strip()
        by_mid = (by0 + by1) / 2.0
        outside_core_y = by_mid < y0 + bh_px * 0.10 or by_mid > y1 - bh_px * 0.10
        extends_into_stem = bx0 < x0 - 16 and (bx1 - bx0) > bw_px * 0.35
        has_prose_cjk = len(clean_t) >= 2 and bool(_NON_CAPTION_CJK_RE.search(clean_t))
        if (
            len(clean_t) >= 5
            or _PROSE_PREFIX_RE.match(clean_t)
            or (has_prose_cjk and (outside_core_y or extends_into_stem))
            or (len(clean_t) >= 3 and (outside_core_y or extends_into_stem))
        ):
            lx0 = max(0, int(bx0) - sx0 - 3)
            ly0 = max(0, int(by0) - sy0 - 3)
            lx1 = min(pw, int(bx1) - sx0 + 3)
            ly1 = min(ph, int(by1) - sy0 + 3)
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
        # Only ignore vertical spine creases / page borders that run all the way across top & bottom padding.
        if cy <= 2 and cy + ch >= ph - 2 and ch > ph * 0.85 and cw < max(16, round(pw * 0.045)):
            continue
        ov_x = min(cx + cw, ix1) - max(cx, ix0)
        ov_y = min(cy + ch, iy1) - max(cy, iy0)
        if ov_x > 0 and ov_y > 0:
            keep_xs.extend([cx, cx + cw])
            keep_ys.extend([cy, cy + ch])

    if not keep_xs:
        return box_1000

    margin = max(8, round(min(w, h) * 0.006))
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


def polish_detected_figure_box(
    img_np: Any,
    box_1000: list[int],
    ocr_boxes: list[tuple[float, float, float, float, str]],
    caption_boxes: list[list[int]] | tuple[list[int], ...] = (),
) -> list[int]:
    """Trim intruding stem prose, absorb adjacent short axis/sub-figure labels, and add clean margins."""
    full_h, full_w = img_np.shape[:2]
    l, t, r, b = list(box_1000)
    bw_u, bh_u = r - l, b - t
    if bw_u < 12 or bh_u < 12:
        return box_1000

    prose_boxes = _prose_ocr_boxes_1000(ocr_boxes, full_w, full_h)

    # 1. Trim single-line wide printed stem/option prose lines intruding into the top/bottom fringe,
    #    and record neighboring prose guardrails so padding never crosses into adjacent stem text.
    min_top_floor = 0
    max_bot_ceil = 1000
    for pbox, ptxt in prose_boxes:
        pl, pt, pr, pb = pbox
        pw_u, ph_u = pr - pl, pb - pt
        if ph_u > 34:
            continue
        ov_x = min(r, pr) - max(l, pl)
        if ov_x <= 0:
            continue
        wide_stem = pl < l - 15 or pw_u >= max(130, round(bw_u * 1.15)) or bool(_PROSE_PREFIX_RE.match(ptxt))
        if not wide_stem:
            continue
        pmid_y = (pt + pb) / 2.0
        if pb <= t + 3:
            min_top_floor = max(min_top_floor, pb + 2)
        elif t - 4 <= pmid_y <= t + min(22, bh_u * 0.20) and pb < b - 18:
            t = max(t, pb + 2)
            min_top_floor = max(min_top_floor, pb + 2)
        elif pt >= b - 3:
            max_bot_ceil = min(max_bot_ceil, pt - 2)
        elif b - min(18, bh_u * 0.15) <= pmid_y <= b + 4 and pt > t + 18:
            b = min(b, pt - 2)
            max_bot_ceil = min(max_bot_ceil, pt - 2)

    cur = _valid_box([l, t, r, b]) or list(box_1000)

    # 2. Absorb nearby short figure captions (e.g. 图甲, 甲, 乙, O, x, y, v0) touching the boundary.
    absorbed_labels: list[list[int]] = []
    for cbox in caption_boxes:
        ov_x = min(cur[2], cbox[2]) - max(cur[0], cbox[0])
        v_gap = max(0, max(cur[1], cbox[1]) - min(cur[3], cbox[3]))
        if ov_x >= min(cur[2] - cur[0], cbox[2] - cbox[0]) * 0.35 and v_gap <= 14:
            absorbed_labels.append(cbox)

    for bx0, by0, bx1, by1, txt in ocr_boxes:
        clean = txt.strip()
        if not clean or len(clean) > 6 or _PROSE_PREFIX_RE.match(clean) or _NON_CAPTION_CJK_RE.search(clean):
            continue
        if not _SHORT_LABEL_RE.match(clean):
            continue
        ob = _valid_box(
            [
                round(bx0 * 1000 / full_w),
                round(by0 * 1000 / full_h),
                round(bx1 * 1000 / full_w),
                round(by1 * 1000 / full_h),
            ]
        )
        if ob is None or (ob[2] - ob[0]) > max(65, round((cur[2] - cur[0]) * 0.6)):
            continue
        h_gap = max(0, max(cur[0], ob[0]) - min(cur[2], ob[2]))
        v_gap = max(0, max(cur[1], ob[1]) - min(cur[3], ob[3]))
        if h_gap <= 8 and v_gap <= 10:
            absorbed_labels.append(ob)

    merged = _union_boxes([cur, *absorbed_labels])
    # 3. Add a crisp 4-unit breathing margin around the detector/label union, respecting prose guardrails.
    pad = 4
    padded = [
        max(0, merged[0] - pad),
        max(min_top_floor, max(0, merged[1] - pad)),
        min(1000, merged[2] + pad),
        min(max_bot_ceil, min(1000, merged[3] + pad)),
    ]
    return _valid_box(padded) or merged


def render_calibrated_grid_jpeg(
    roi_pil: Image.Image,
    proposals: list[VisualProposal] | None = None,
) -> str:
    """Overlay a calibrated 0-1000 grid and optional Set-of-Mark green F1..Fn boxes onto an ROI image."""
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
        badge_font = ImageFont.load_default(size=max(16, round(min(w, h) * 0.023)))
    except TypeError:  # pragma: no cover - older Pillow fallback
        font = ImageFont.load_default()
        small_font = font
        badge_font = font

    grid_alpha_major = 110 if proposals else 145
    grid_alpha_minor = 45 if proposals else 65
    for g in range(50, 1000, 50):
        x = round(g * w / 1000)
        y = round(g * h / 1000)
        major = g % 100 == 0
        draw.line([(x, 0), (x, h)], fill=(220, 30, 30, grid_alpha_major if major else grid_alpha_minor), width=2 if major else 1)
        draw.line([(0, y), (w, y)], fill=(25, 90, 230, grid_alpha_major if major else grid_alpha_minor), width=2 if major else 1)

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

    if not proposals:
        for gx in (200, 400, 600, 800):
            for gy in (200, 400, 600, 800):
                x, y = round(gx * w / 1000), round(gy * h / 1000)
                lbl = f"{gx},{gy}"
                bb = draw.textbbox((0, 0), lbl, font=small_font)
                tw, th = bb[2] - bb[0], bb[3] - bb[1]
                draw.rectangle([x + 2, y + 2, x + tw + 6, y + th + 5], fill=(255, 255, 230, 220))
                draw.text((x + 4, y + 3), lbl, fill=(30, 30, 30, 255), font=small_font)
    else:
        for prop in proposals:
            px0 = max(0, round(prop.roi_box[0] * w / 1000))
            py0 = max(0, round(prop.roi_box[1] * h / 1000))
            px1 = min(w - 1, round(prop.roi_box[2] * w / 1000))
            py1 = min(h - 1, round(prop.roi_box[3] * h / 1000))
            if px1 <= px0 + 4 or py1 <= py0 + 4:
                continue
            draw.rectangle(
                [px0, py0, px1, py1],
                fill=(16, 185, 129, 24),
                outline=(5, 150, 105, 245),
                width=3,
            )
            bb = draw.textbbox((0, 0), prop.label, font=badge_font)
            tw, th = bb[2] - bb[0], bb[3] - bb[1]
            by0 = py0 - th - 6 if py0 >= th + 8 else py0 + 2
            bx0 = min(max(2, px0), max(2, w - tw - 10))
            draw.rectangle(
                [bx0, by0, bx0 + tw + 8, by0 + th + 5],
                fill=(5, 150, 105, 245),
                outline=(255, 255, 255, 245),
                width=1,
            )
            draw.text((bx0 + 4, by0 + 1), prop.label, fill=(255, 255, 255, 255), font=badge_font)

    comp = Image.alpha_composite(roi_pil.convert("RGBA"), overlay).convert("RGB")
    buf = io.BytesIO()
    comp.save(buf, format="JPEG", quality=85)
    return base64.b64encode(buf.getvalue()).decode("ascii")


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


def _estimate_question_y_bands(
    records: list[dict],
    ocr_boxes: list[tuple[float, float, float, float, str]],
    full_h: int,
) -> list[tuple[int, int]]:
    """Estimate [y_top, y_bottom] (0-1000) vertical bands for each question on a page."""
    n = len(records)
    if n == 0:
        return []
    if n == 1 or not ocr_boxes:
        return [(0, 1000)] * n

    ocr_lines = sorted(
        (
            round(by0 * 1000 / full_h),
            round(by1 * 1000 / full_h),
            re.sub(r"\s+", "", txt),
        )
        for _, by0, _, by1, txt in ocr_boxes
        if txt.strip()
    )
    anchors: list[int | None] = [None] * n
    last_y = -1
    for i, rec in enumerate(records):
        num = str(rec.get("number") or "").strip()
        stem_clean = re.sub(r"[\s$\\\W_]+", "", str(rec.get("question") or ""))[:10]
        num_re = re.compile(rf"^(?:[（(\[【][^）)】\]]+[）)】\]]\s*)?{re.escape(num)}[.．、)）]") if num else None
        best_y: int | None = None
        for y0, _, txt in ocr_lines:
            if y0 < last_y - 5:
                continue
            if num_re and num_re.match(txt):
                best_y = y0
                break
            if len(stem_clean) >= 4 and stem_clean[:5] in re.sub(r"[\W_]+", "", txt):
                best_y = y0
                break
        if best_y is not None:
            anchors[i] = best_y
            last_y = best_y

    # Interpolate any missing question anchors monotonically.
    min_y = ocr_lines[0][0] if ocr_lines else 40
    max_y = ocr_lines[-1][1] if ocr_lines else 960
    span = max(100, max_y - min_y)
    resolved: list[int] = []
    for i in range(n):
        if anchors[i] is not None:
            resolved.append(anchors[i])  # type: ignore[arg-type]
        else:
            prev_y = resolved[-1] if resolved else min_y
            est = min_y + round(span * i / n)
            resolved.append(max(prev_y, est))

    bands: list[tuple[int, int]] = []
    for i in range(n):
        top = max(0, resolved[i] - 18) if i > 0 else 0
        bottom = min(1000, resolved[i + 1] + 8) if i + 1 < n else 1000
        bands.append((top, max(top + 20, bottom)))
    return bands


def match_proposals_to_questions_spatially(
    full_np: Any,
    records: list[dict],
    proposals: list[VisualProposal],
    ocr_boxes: list[tuple[float, float, float, float, str]],
    caption_boxes: list[list[int]] | tuple[list[int], ...] = (),
) -> list[list[int] | None]:
    """Deterministically assign high-confidence layout figure proposals to questions without VLM."""
    if not records:
        return []
    confident = [p for p in proposals if p.score >= 0.45]
    if not confident:
        return [None] * len(records)

    full_h = full_np.shape[0]
    bands = _estimate_question_y_bands(records, ocr_boxes, full_h)
    mentions = [question_mentions_figure(rec) for rec in records]
    assigned: list[list[list[int]]] = [[] for _ in records]

    for prop in confident:
        cy = (prop.full_box[1] + prop.full_box[3]) / 2.0
        candidates: list[tuple[float, int]] = []
        for idx, (b_top, b_bot) in enumerate(bands):
            if b_top - 22 <= cy <= b_bot + 16:
                mid = (b_top + b_bot) / 2.0
                dist = abs(cy - mid)
                bonus = -120.0 if mentions[idx] else 0.0
                candidates.append((dist + bonus, idx))
        if not candidates and len(records) == 1 and (mentions[0] or prop.score >= 0.7):
            candidates.append((0.0, 0))
        if candidates:
            _, best_idx = min(candidates)
            if mentions[best_idx] or prop.score >= 0.75:
                assigned[best_idx].append(prop.full_box)

    results: list[list[int] | None] = []
    for boxes in assigned:
        if not boxes:
            results.append(None)
        else:
            union = _union_boxes(boxes)
            results.append(polish_detected_figure_box(full_np, union, ocr_boxes, caption_boxes))
    return results


def assign_page_figures_from_layout(page: Any, page_questions: list[dict]) -> None:
    """Populate ``figure_crop`` on bank-mode photo/scanned PDF questions using local ONNX layout."""
    if not page_questions or min(page.rect.width, page.rect.height) < 280:
        return
    if all(q.get("figure_crop") is not None for q in page_questions):
        return
    if not any(question_mentions_figure(q) for q in page_questions):
        return
    try:
        import numpy as np
        import pymupdf

        dim = max(page.rect.width, page.rect.height)
        scale = min(2.0, 1800 / dim) if dim > 0 else 1.0
        pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
        full_np = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)
        rx0, ry0, rx1, ry1, ocr_boxes = detect_content_roi(full_np)
        proposals, caption_boxes = detect_visual_proposals(full_np, (rx0, ry0, rx1, ry1), ocr_boxes)
        matched = match_proposals_to_questions_spatially(
            full_np, page_questions, proposals, ocr_boxes, caption_boxes
        )
        for q, box in zip(page_questions, matched, strict=True):
            if q.get("figure_crop") is None and box is not None:
                q["figure_crop"] = box
    except Exception:
        _logger.debug("Local layout figure assignment failed on page %d", page.number + 1, exc_info=True)


def _snap_vlm_box_to_proposals(
    vlm_box: list[int],
    proposals: list[VisualProposal],
) -> list[int] | None:
    """If a fallback VLM box strongly matches detected layout proposal(s), snap to exact detector edges."""
    matched: list[list[int]] = []
    for prop in proposals:
        if prop.score < 0.35:
            continue
        inter = _box_intersection(vlm_box, prop.full_box)
        p_area = max(1, _box_area(prop.full_box))
        if _box_iou(vlm_box, prop.full_box) >= 0.48 or (inter / p_area >= 0.82 and _box_area(vlm_box) <= p_area * 2.2):
            matched.append(prop.full_box)
    return _union_boxes(matched) if matched else None


def refine_mistake_page_crops(
    page: Any,
    records: list[dict],
    client: Any,
    timeout: float,
    *,
    budgets: tuple[int | None, ...] = (32768, 16384, None),
) -> list[dict]:
    """Refine ``figure_bbox`` and ``answer_bbox`` via ONNX layout proposals + Set-of-Mark VLM grounding."""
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
        proposals, caption_boxes = detect_visual_proposals(full_np, (rx0, ry0, rx1, ry1), ocr_boxes)
        b64 = render_calibrated_grid_jpeg(full_pil.crop((rx0, ry0, rx1, ry1)), proposals=proposals or None)
    except Exception:
        _logger.debug("Failed to prepare Set-of-Mark / calibrated grid image", exc_info=True)
        return records

    proposal_by_id = {p.label.upper(): p for p in proposals}
    candidates_text = (
        ", ".join(f"{p.label}:{p.roi_box}" for p in proposals)
        if proposals
        else "(none detected — use figure_bbox with the 0-1000 RED/BLUE grid if a printed diagram exists)"
    )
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
    prompt = _SOM_GRID_GROUNDING_PROMPT.replace("{candidates_text}", candidates_text).replace("{q_list}", q_summary)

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
                        image_filename=f"som-grid-page-{page.number + 1}.jpg",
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
            _logger.debug("SoM/grid grounding VLM call failed on page %d", page.number + 1, exc_info=True)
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

    spatial_fallback = (
        match_proposals_to_questions_spatially(full_np, records, proposals, ocr_boxes, caption_boxes)
        if parsed_boxes is None
        else [None] * len(records)
    )

    for idx, rec in enumerate(records):
        grounded = by_index.get(idx)
        fig_box: list[int] | None = None
        used_detector = False

        if grounded is not None:
            raw_ids = grounded.get("figure_ids")
            selected_boxes: list[list[int]] = []
            if isinstance(raw_ids, list):
                for fid in raw_ids:
                    key = str(fid or "").strip().upper()
                    if key in proposal_by_id:
                        selected_boxes.append(proposal_by_id[key].full_box)
            if selected_boxes:
                fig_box = _union_boxes(selected_boxes)
                used_detector = True
                if grounded.get("figure_bbox") is not None:
                    mapped_extra = _map_roi_box(grounded.get("figure_bbox"), rx0, ry0, rw, rh, full_w, full_h)
                    if mapped_extra is not None:
                        # Only expand a detector box if VLM explicitly flagged a clipped side (>22 units wider/taller).
                        if (
                            mapped_extra[0] < fig_box[0] - 22
                            or mapped_extra[2] > fig_box[2] + 22
                            or mapped_extra[3] > fig_box[3] + 22
                        ):
                            fig_box = _union_boxes(
                                [
                                    fig_box,
                                    [
                                        min(fig_box[0], mapped_extra[0]),
                                        fig_box[1],
                                        max(fig_box[2], mapped_extra[2]),
                                        max(fig_box[3], mapped_extra[3]),
                                    ],
                                ]
                            )
            elif grounded.get("figure_bbox") is not None:
                mapped = _map_roi_box(grounded.get("figure_bbox"), rx0, ry0, rw, rh, full_w, full_h)
                if mapped is not None:
                    snapped_prop = _snap_vlm_box_to_proposals(mapped, proposals)
                    if snapped_prop is not None:
                        fig_box = snapped_prop
                        used_detector = True
                    else:
                        fig_box = mapped
        else:
            if spatial_fallback[idx] is not None:
                fig_box = spatial_fallback[idx]
                used_detector = True
            else:
                fig_box = _valid_box(rec.get("figure_bbox"))

        if fig_box is not None:
            if used_detector:
                fig_box = polish_detected_figure_box(full_np, fig_box, ocr_boxes, caption_boxes)
            else:
                fig_box = refine_figure_box_cv(full_np, fig_box, ocr_boxes)
            if not has_meaningful_ink(full_np, fig_box):
                fig_box = None
        rec["figure_bbox"] = fig_box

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
