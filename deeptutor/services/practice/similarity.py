"""Math-aware canonicalization, content hashing, and structural shingle similarity."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from typing import Any, Literal
import unicodedata

DedupAction = Literal[
    "auto",
    "merge_existing",
    "merge_mistake",
    "save_as_variant",
    "save_new",
]

SIMILARITY_THRESHOLD = 0.85

_PDF_IMPORT_PATH = r"/api/question-notebook/practice/pdf-imports/[\w-]+"
_PDF_EXCERPT_IMAGE = re.compile(
    r"!\[[^\]\n]*\]\(" + _PDF_IMPORT_PATH + r"/excerpt/[\d/]+(?:\?[^)]*)?\)"
)
_FIGURE_IMAGE = re.compile(
    r"!\[Question figure\]\(" + _PDF_IMPORT_PATH + r"/crop/[\d/]+(?:\?[^)]*)?\)"
)
_MARKDOWN_IMAGE = re.compile(r"!\[[^\]]*\]\([^)]*\)")

_FULLWIDTH_MAP = str.maketrans(
    {
        "（": "(",
        "）": ")",
        "［": "[",
        "］": "]",
        "｛": "{",
        "｝": "}",
        "＋": "+",
        "－": "-",
        "−": "-",
        "–": "-",
        "—": "-",
        "＝": "=",
        "＜": "<",
        "＞": ">",
        "，": ",",
        "、": ",",
        "：": ":",
        "；": ";",
        "？": "?",
        "！": "!",
        "≤": r"\le ",
        "≥": r"\ge ",
        "≠": r"\ne ",
        "×": r"\times ",
        "÷": r"\div ",
        "±": r"\pm ",
        "∞": r"\infty ",
        "π": r"\pi ",
        "→": r"\to ",
    }
)

_MATH_DELIMITERS = re.compile(r"\$\$|\$|\\\(|\\\)|\\\[|\\\]")
_DECORATIVE_MACROS = re.compile(
    r"\\(?:left\.|right\.|left|right|bigl|bigr|Bigl|Bigr|biggl|biggr|Biggl|Biggr|big|Big|bigg|Bigg"
    r"|displaystyle|textstyle|scriptstyle|limits|nolimits|quad|qquad)(?![a-zA-Z])"
)
_SPACING_MACROS = re.compile(r"\\[,;:! ]|~")
_FRAC_VARIANTS = re.compile(r"\\(?:dfrac|tfrac|cfrac)(?![a-zA-Z])")
_FRAC_BARE_BOTH = re.compile(r"\\frac\s*([0-9a-zA-Z])\s*([0-9a-zA-Z])")
_FRAC_BARE_RIGHT = re.compile(r"\\frac\s*\{([^{}]+)\}\s*([0-9a-zA-Z])")
_FRAC_BARE_LEFT = re.compile(r"\\frac\s*([0-9a-zA-Z])\s*\{([^{}]+)\}")
_SQRT_BARE = re.compile(r"\\sqrt\s*([0-9a-zA-Z])")
_OPERATORNAME = re.compile(r"\\operatorname\*?\s*\{\s*([a-zA-Z]+)\s*\}")
_FONT_WRAPPER = re.compile(
    r"\\(?:mathrm|mathit|mathbf|mathsf|mathtt|text|textrm|textbf)\s*\{\s*([0-9a-zA-Z]+)\s*\}"
)
_STD_FUNCTIONS = re.compile(
    r"\\(arcsin|arccos|arctan|sin|cos|tan|cot|sec|csc|sinh|cosh|tanh|ln|lg|log|lim|max|min|sup|inf|det|gcd)(?![a-zA-Z])"
)
_RELATION_ALIASES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\\(?:leqslant|leq)(?![a-zA-Z])"), r"\\le"),
    (re.compile(r"\\(?:geqslant|geq)(?![a-zA-Z])"), r"\\ge"),
    (re.compile(r"\\neq(?![a-zA-Z])"), r"\\ne"),
    (re.compile(r"\\(?:rightarrow|longrightarrow)(?![a-zA-Z])"), r"\\to"),
    (re.compile(r"\\(?:cdotp|centerdot)(?![a-zA-Z])"), r"\\cdot"),
)
_SINGLE_CHAR_SUPER_SUB = re.compile(r"([\^_])\s*\{\s*([0-9a-zA-Z])\s*\}")
_PROSE_PUNCT = re.compile(r"[。？！?!．.]+(?=\s*$)|[。？！?!]")
_SPACE_BEFORE_NON_ALPHA = re.compile(r"(\\[a-zA-Z]+)\s+(?=[^a-zA-Z])")
_WHITESPACE = re.compile(r"\s+")
_OP_SURROUND_SPACE = re.compile(r"\s*([+\-*/=<>^_,:;()\[\]{}])\s*")

_NUMBER = re.compile(r"-?\d+(?:\.\d+)?")
_UNSIGNED_NUMBER = re.compile(r"\d+(?:\.\d+)?")
_LATEX_COMMAND = re.compile(r"\\[a-zA-Z]+")
_NON_WORD = re.compile(r"[^\w\u4e00-\u9fff]+", re.UNICODE)
_CJK_OR_MATH = re.compile(r"[\u4e00-\u9fff]|\\[a-zA-Z]+|[=^_+\-<>]")
_LATIN_WORDS = re.compile(r"[a-zA-Z]{2,}")
_MATH_SIGN_OPS = re.compile(r"\\(?:le|ge|ne|times|cdot|div|cup|cap|subset|subseteq|in)|[+\-=<>]")


def strip_pdf_excerpt_images(text: str) -> str:
    """Remove full-question PDF excerpt embeds while keeping cropped figures."""
    return _PDF_EXCERPT_IMAGE.sub("", str(text or ""))


def strip_question_media(text: str) -> str:
    """Remove all markdown images (PDF excerpts, cropped figures, external URLs)."""
    cleaned = _FIGURE_IMAGE.sub("", _PDF_EXCERPT_IMAGE.sub("", str(text or "")))
    return _MARKDOWN_IMAGE.sub("", cleaned)


def normalize_math_text(text: str) -> str:
    """Canonicalize equivalent LaTeX and punctuation without collapsing parameters.

    Equivalent writings such as ``\\dfrac{1}{2}x^{2}`` and ``\\frac12 x^2`` map
    to the same string, while parameter changes (``1/3``, ``-4x``, ``\\times`` vs
    ``\\cdot``) remain distinct so variants are never silently merged.
    """
    raw = unicodedata.normalize("NFKC", strip_question_media(text))
    raw = raw.translate(_FULLWIDTH_MAP)
    raw = _MATH_DELIMITERS.sub(" ", raw)
    raw = _FRAC_VARIANTS.sub(r"\\frac", raw)
    raw = _DECORATIVE_MACROS.sub(" ", raw)
    raw = _SPACING_MACROS.sub(" ", raw)
    raw = _OPERATORNAME.sub(r"\1", raw)
    raw = _FONT_WRAPPER.sub(r"\1", raw)
    raw = _STD_FUNCTIONS.sub(r"\1", raw)
    for pattern, replacement in _RELATION_ALIASES:
        raw = pattern.sub(replacement, raw)
    raw = _FRAC_BARE_BOTH.sub(r"\\frac{\1}{\2}", raw)
    raw = _FRAC_BARE_RIGHT.sub(r"\\frac{\1}{\2}", raw)
    raw = _FRAC_BARE_LEFT.sub(r"\\frac{\1}{\2}", raw)
    raw = _SQRT_BARE.sub(r"\\sqrt{\1}", raw)
    raw = _SINGLE_CHAR_SUPER_SUB.sub(r"\1\2", raw)
    raw = _PROSE_PUNCT.sub(" ", raw)
    raw = _WHITESPACE.sub(" ", raw).strip()
    raw = _OP_SURROUND_SPACE.sub(r"\1", raw)
    raw = re.sub(r"\s+(?=\\)", "", raw)
    raw = _SPACE_BEFORE_NON_ALPHA.sub(r"\1", raw)
    # Remove spaces adjacent to CJK characters so OCR spacing noise vanishes.
    raw = re.sub(r"\s*([\u4e00-\u9fff])\s*", r"\1", raw)
    return raw.casefold().strip()


def normalize_options_map(options: dict[str, Any] | None) -> dict[str, str]:
    if not isinstance(options, dict):
        return {}
    normalized: dict[str, str] = {}
    for key, value in options.items():
        clean_key = unicodedata.normalize("NFKC", str(key or "")).strip().upper()
        if not clean_key:
            continue
        normalized[clean_key] = normalize_math_text(str(value or ""))
    return normalized


def canonical_question_hash(
    question: str,
    options: dict[str, Any] | None = None,
    question_id: str = "",
) -> str:
    """SHA-256 identity invariant to LaTeX macro formatting and OCR spacing."""
    stem = normalize_math_text(question)
    fallback = " ".join(unicodedata.normalize("NFC", str(question_id or question or "")).split())
    identity = (
        stem or fallback,
        normalize_options_map(options),
    )
    return hashlib.sha256(
        json.dumps(identity, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()


def question_shingles(text: str, *, mask_numbers: bool = True) -> set[str]:
    """Character bigrams of a question stem with numbers masked to ``#``."""
    normalized = strip_question_media(text)
    normalized = unicodedata.normalize("NFKC", normalized).translate(_FULLWIDTH_MAP)
    if mask_numbers:
        normalized = _NUMBER.sub("#", normalized)
    normalized = _LATEX_COMMAND.sub(" ", normalized)
    normalized = _NON_WORD.sub("", normalized).lower()
    if not normalized:
        return set()
    if len(normalized) == 1:
        return {normalized}
    return {normalized[index : index + 2] for index in range(len(normalized) - 1)}


def skeleton_similarity(left: str, right: str) -> float:
    """Jaccard similarity in [0, 1] over structural question skeletons."""
    first, second = question_shingles(left), question_shingles(right)
    if not first or not second:
        return 0.0
    return len(first & second) / len(first | second)


def literal_similarity(left: str, right: str) -> float:
    """Jaccard similarity in [0, 1] preserving numeric parameters."""
    first = question_shingles(normalize_math_text(left), mask_numbers=False)
    second = question_shingles(normalize_math_text(right), mask_numbers=False)
    if not first or not second:
        return 0.0
    return len(first & second) / len(first | second)


def _has_rich_structure(stem: str) -> bool:
    """Avoid matching synthetic 1-word placeholders like 'Question 1' vs 'Question 2'."""
    cleaned = strip_question_media(stem).strip()
    if not cleaned:
        return False
    cjk_or_math = len(_CJK_OR_MATH.findall(cleaned))
    if cjk_or_math >= 6:
        return True
    words = _LATIN_WORDS.findall(cleaned)
    return len(words) >= 4 and len(cleaned) >= 18


def parameter_signature(
    question: str,
    options: dict[str, Any] | None = None,
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[tuple[str, str], ...]]:
    """Extract numbers, mathematical operators, and canonical options."""
    canonical = normalize_math_text(question)
    numbers = tuple(_UNSIGNED_NUMBER.findall(canonical))
    ops = tuple(_MATH_SIGN_OPS.findall(canonical))
    opts = tuple(sorted(normalize_options_map(options).items()))
    return numbers, ops, opts


def resolve_dedup_action(
    requested: str | None,
    match: dict[str, Any] | None,
    *,
    target: Literal["bank", "mistakes"],
) -> Literal["merge_existing", "merge_mistake", "save_as_variant", "save_new"]:
    """Resolve ``auto`` or explicit dedup preference into a concrete commit action."""
    valid_explicit = {"merge_existing", "merge_mistake", "save_as_variant", "save_new"}
    if requested in valid_explicit and match is not None:
        return requested  # type: ignore[return-value]
    if requested == "save_new" or match is None:
        return "save_new"
    suggested = str(match.get("suggested_action") or "")
    if suggested in valid_explicit:
        return suggested  # type: ignore[return-value]
    if match.get("match_kind") == "exact":
        return "merge_mistake" if target == "mistakes" else "merge_existing"
    return "save_as_variant"


def _question_preview(text: str, limit: int = 120) -> str:
    collapsed = " ".join(strip_pdf_excerpt_images(text).split())
    return collapsed if len(collapsed) <= limit else collapsed[: limit - 1] + "…"


def find_import_dedup_matches(
    conn: sqlite3.Connection,
    questions: list[dict[str, Any]],
    *,
    target: Literal["bank", "mistakes"] = "bank",
    threshold: float = SIMILARITY_THRESHOLD,
) -> list[dict[str, Any] | None]:
    """Detect exact math-equivalent duplicates and parameter-changed variants.

    Exact math-canonical matches suggest merging (``merge_mistake`` for mistake
    imports, ``merge_existing`` for bank imports). Structural shingle matches
    whose parameters or answers differ suggest ``save_as_variant`` so variants
    are never accidentally collapsed into the mother question.
    """
    if not questions:
        return []

    rows = conn.execute(
        """
        SELECT n.id, n.question, n.question_type, n.options_json, n.correct_answer,
               n.parent_entry_id
        FROM notebook_entries n
        LEFT JOIN sessions s ON s.id = n.session_id
        WHERE (n.session_id IS NULL OR s.deleted_at IS NULL)
          AND NOT EXISTS (
              SELECT 1
              FROM practice_pdf_sources ps
              INNER JOIN practice_pdf_imports pi ON pi.id = ps.document_id
              WHERE ps.entry_id = n.id AND pi.deleted_at IS NOT NULL
          )
        ORDER BY n.updated_at DESC, n.id DESC
        """
    ).fetchall()
    if not rows:
        return [None for _ in questions]

    by_hash: dict[str, dict[str, Any]] = {}
    candidates: list[dict[str, Any]] = []
    for row in rows:
        try:
            opts = json.loads(row["options_json"] or "{}")
            if not isinstance(opts, dict):
                opts = {}
        except ValueError:
            opts = {}
        entry_id = int(row["id"])
        stem = str(row["question"] or "")
        digest = canonical_question_hash(stem, opts)
        record = {
            "entry_id": entry_id,
            "root_entry_id": int(row["parent_entry_id"])
            if row["parent_entry_id"] is not None
            else entry_id,
            "question": stem,
            "question_preview": _question_preview(stem),
            "question_type": str(row["question_type"] or ""),
            "options": opts,
            "correct_answer": str(row["correct_answer"] or ""),
            "canonical_stem": normalize_math_text(stem),
            "shingles": question_shingles(stem),
            "signature": parameter_signature(stem, opts),
        }
        by_hash.setdefault(digest, record)
        candidates.append(record)

    results: list[dict[str, Any] | None] = []
    for item in questions:
        stem = str(item.get("question") or "")
        opts = item.get("options") if isinstance(item.get("options"), dict) else {}
        answer = normalize_math_text(str(item.get("correct_answer") or ""))
        digest = canonical_question_hash(stem, opts)

        exact = by_hash.get(digest)
        if exact is not None and exact["canonical_stem"]:
            exact_answer = normalize_math_text(exact["correct_answer"])
            answer_conflict = bool(answer and exact_answer and answer != exact_answer)
            suggested: DedupAction = (
                "save_as_variant"
                if answer_conflict
                else ("merge_mistake" if target == "mistakes" else "merge_existing")
            )
            results.append(
                {
                    "entry_id": exact["entry_id"],
                    "root_entry_id": exact["root_entry_id"],
                    "question_preview": exact["question_preview"],
                    "correct_answer": exact["correct_answer"],
                    "match_kind": "similar" if answer_conflict else "exact",
                    "similarity": 1.0,
                    "parameters_differ": answer_conflict,
                    "suggested_action": suggested,
                }
            )
            continue

        if not _has_rich_structure(stem):
            results.append(None)
            continue

        inc_shingles = question_shingles(stem)
        if not inc_shingles:
            results.append(None)
            continue
        inc_sig = parameter_signature(stem, opts)

        best: dict[str, Any] | None = None
        best_score = 0.0
        for cand in candidates:
            cand_shingles = cand["shingles"]
            if not cand_shingles:
                continue
            union = len(inc_shingles | cand_shingles)
            if not union:
                continue
            sim = len(inc_shingles & cand_shingles) / union
            if sim < threshold:
                continue
            if sim > best_score:
                best_score = sim
                best = cand

        if best is None:
            results.append(None)
            continue

        cand_answer = normalize_math_text(best["correct_answer"])
        params_differ = (inc_sig != best["signature"]) or bool(
            answer and cand_answer and answer != cand_answer
        )
        lit_sim = literal_similarity(stem, best["question"])
        if not params_differ and lit_sim >= 0.92:
            suggested = "merge_mistake" if target == "mistakes" else "merge_existing"
            match_kind = "exact"
        else:
            suggested = "save_as_variant"
            match_kind = "similar"

        results.append(
            {
                "entry_id": best["root_entry_id"]
                if suggested == "save_as_variant"
                else best["entry_id"],
                "root_entry_id": best["root_entry_id"],
                "question_preview": best["question_preview"],
                "correct_answer": best["correct_answer"],
                "match_kind": match_kind,
                "similarity": round(best_score, 3),
                "parameters_differ": params_differ,
                "suggested_action": suggested,
            }
        )
    return results
