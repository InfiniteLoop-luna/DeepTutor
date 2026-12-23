"""Hybrid Question Bank search index: SQLite FTS5 + semantic embeddings + RRF."""

from __future__ import annotations

from array import array
import asyncio
import concurrent.futures
import hashlib
import json
import logging
import math
from pathlib import Path
import re
import sqlite3
import time
from typing import Callable

from .curriculum import get_question_bank_catalog, iter_textbook_sections
from .similarity import (
    normalize_math_text,
    question_shingles,
    strip_question_media,
)

logger = logging.getLogger(__name__)

RRF_K = 60
EMBEDDING_SYNC_BATCH_LIMIT = 48
_EMBED_COOLDOWN_SECONDS = 60.0
_last_embed_failure_at: float = 0.0

_CJK_RUN = re.compile(r"[\u4e00-\u9fff]+")
_WORD_OR_SYMBOL_TOKEN = re.compile(r"[a-zA-Z0-9_%]{2,}")
_PURE_LITERAL_QUERY = re.compile(r"^[a-zA-Z0-9_%.\-/^=]+$")

_ERROR_CAUSE_TERMS: dict[str, str] = {
    "careless_reading": "审题遗漏 审题粗心 看错条件 Misread Question careless_reading",
    "concept_confusion": "概念混淆 定义不清 性质混淆 Concept Confusion concept_confusion",
    "strategy_stuck": "思路卡壳 破题受阻 没有思路 Strategy Blocked strategy_stuck",
    "formula_misuse": "公式误用 定理误用 套错公式 Formula Misuse formula_misuse",
    "calculation_slip": "计算失误 运算出错 算错符号 Calculation Slip calculation_slip",
    "incomplete_cases": "分类讨论 漏解 少讨论 边界遗漏 Incomplete Cases incomplete_cases",
}

_MATH_CONCEPT_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r"\\sqrt\{ab\}|2\\sqrt|\\frac\{a\+b\}\{2\}|a\+b\s*\\(?:ge|geqslant|leq|le)", re.I),
        "基本不等式 均值不等式 amgm inequality",
    ),
    (
        re.compile(r"f'\(|f''\(|\\frac\{\s*d\s*y?\s*\}\{\s*d\s*x\s*\}|导数|单调|极值|切线", re.I),
        "导数 求导 单调区间 极值 切线 derivative",
    ),
    (
        re.compile(r"\\lim\b|\\to\s*(?:0|[+-]?\\infty)|洛必达|极限", re.I),
        "极限 趋近 未定式 洛必达法则 limit lhopital",
    ),
    (
        re.compile(r"\\int\b|积分", re.I),
        "积分 定积分 不定积分 微积分 integral",
    ),
    (
        re.compile(
            r"\\frac\{x\^2\}\{|\b[xy]\^2\s*=\s*[+-]?\d*[p]?[xy]\b|椭圆|双曲线|抛物线|离心率|焦点|准线",
            re.I,
        ),
        "圆锥曲线 椭圆 双曲线 抛物线 离心率 conic ellipse hyperbola parabola",
    ),
    (
        re.compile(r"斜率|y\s*=\s*kx|k\s*=\s*\\frac\{y", re.I),
        "直线 斜率 联立 判别式 slope line",
    ),
    (
        re.compile(r"\\(?:sin|cos|tan|cot|arcsin|arccos|arctan)\b|\\omega|\\varphi", re.I),
        "三角函数 正弦 余弦 正切 周期 诱导公式 trigonometric",
    ),
    (
        re.compile(r"\\(?:vec|overrightarrow)\b|向量", re.I),
        "平面向量 空间向量 数量积 点乘 叉乘 vector",
    ),
    (
        re.compile(r"\b[aS]_\{?n(?:[+-]1)?\}?\b|数列|等差|等比", re.I),
        "数列 通项公式 前n项和 等差数列 等比数列 sequence",
    ),
    (
        re.compile(r"\\(?:ln|lg|log)\b|e\^\{?x\}?", re.I),
        "对数 对数函数 指数 指数函数 logarithm exponential",
    ),
    (
        re.compile(r"\\binom\b|P\([A-Z]|期望|方差|概率|分布列", re.I),
        "概率 统计 期望 方差 排列组合 probability",
    ),
)

_STOP_BIGRAMS = frozenset(
    {
        "一道",
        "关于",
        "有关",
        "题目",
        "问题",
        "哪些",
        "什么",
        "怎么",
        "如何",
        "为什么",
        "求证",
        "已知",
        "容易",
        "常见",
        "相关",
        "类型",
        "题型",
        "的题",
        "题的",
        "的函",
        "数的",
        "情况",
        "时候",
    }
)
_STOP_CHARS = "的了呢吗吧啊与及或把被让在从向对给为是和有这那个道题求找"
_STOP_WORDS = frozenset(
    {
        "the",
        "and",
        "for",
        "with",
        "that",
        "this",
        "from",
        "what",
        "which",
        "find",
        "question",
        "questions",
        "problem",
        "problems",
        "about",
    }
)

_SECTION_LABELS_CACHE: dict[str, str] | None = None


def _section_labels_map() -> dict[str, str]:
    global _SECTION_LABELS_CACHE
    if _SECTION_LABELS_CACHE is not None:
        return _SECTION_LABELS_CACHE
    mapping: dict[str, str] = {}
    try:
        catalog = get_question_bank_catalog()
        for subject in catalog.subjects:
            mapping[subject.id] = subject.title
            for volume in subject.volumes:
                mapping[volume.id] = f"{subject.title} {volume.title}"
                for chapter in volume.chapters:
                    chapter_label = f"{subject.title} {volume.title} {chapter.number} {chapter.title}"
                    mapping[chapter.id] = chapter_label
                    for section in chapter.sections:
                        mapping[section.id] = f"{chapter_label} {section.number} {section.title}"
            for section in iter_textbook_sections(subject.volumes):
                mapping.setdefault(section.id, f"{subject.title} {section.number} {section.title}")
    except Exception:
        mapping = {}
    _SECTION_LABELS_CACHE = mapping
    return mapping


def _cjk_ngrams(text: str) -> list[str]:
    grams: list[str] = []
    for match in _CJK_RUN.finditer(text):
        run = match.group(0)
        if len(run) == 1:
            grams.append(run)
            continue
        for idx in range(len(run) - 1):
            grams.append(run[idx : idx + 2])
        for idx in range(len(run) - 2):
            grams.append(run[idx : idx + 3])
    return grams


def _math_concept_hints(*texts: str) -> str:
    combined = "\n".join(t for t in texts if t)
    if not combined:
        return ""
    hints = [terms for pattern, terms in _MATH_CONCEPT_PATTERNS if pattern.search(combined)]
    return " ".join(hints)


def build_fts_field(text: str, *, include_math_hints: bool = False) -> str:
    """Expand raw text with math-canonical text and CJK n-grams for FTS5."""
    cleaned = strip_question_media(text).strip()
    if not cleaned:
        return ""
    parts = [cleaned]
    norm = normalize_math_text(cleaned)
    if norm and norm != cleaned:
        parts.append(norm)
    grams = _cjk_ngrams(cleaned)
    if grams:
        parts.append(" ".join(grams))
    if include_math_hints:
        hints = _math_concept_hints(cleaned, norm)
        if hints:
            parts.append(hints)
            hint_grams = _cjk_ngrams(hints)
            if hint_grams:
                parts.append(" ".join(hint_grams))
    return " ".join(parts)


def ensure_search_index(conn: sqlite3.Connection) -> None:
    """Create FTS5 virtual table, state tracking triggers, and embedding store."""
    conn.executescript(
        """
        CREATE VIRTUAL TABLE IF NOT EXISTS notebook_entries_fts USING fts5(
            entry_id UNINDEXED,
            stem_text,
            answer_text,
            explanation_text,
            diagnosis_text,
            meta_text,
            tokenize = "unicode61 tokenchars '_%'"
        );
        CREATE TABLE IF NOT EXISTS notebook_search_index_state (
            entry_id INTEGER PRIMARY KEY REFERENCES notebook_entries(id) ON DELETE CASCADE,
            fts_digest TEXT NOT NULL,
            updated_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS notebook_entry_embeddings (
            entry_id INTEGER PRIMARY KEY REFERENCES notebook_entries(id) ON DELETE CASCADE,
            model_key TEXT NOT NULL,
            content_digest TEXT NOT NULL,
            dim INTEGER NOT NULL,
            vector_blob BLOB NOT NULL,
            updated_at REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_notebook_entry_embeddings_model
            ON notebook_entry_embeddings(model_key);

        DROP TRIGGER IF EXISTS notebook_search_dirty_entry_update;
        CREATE TRIGGER notebook_search_dirty_entry_update
        AFTER UPDATE ON notebook_entries
        BEGIN
            DELETE FROM notebook_search_index_state WHERE entry_id = NEW.id;
        END;

        CREATE TRIGGER IF NOT EXISTS notebook_search_dirty_entry_delete
        AFTER DELETE ON notebook_entries
        BEGIN
            DELETE FROM notebook_entries_fts WHERE rowid = OLD.id;
            DELETE FROM notebook_search_index_state WHERE entry_id = OLD.id;
            DELETE FROM notebook_entry_embeddings WHERE entry_id = OLD.id;
        END;

        CREATE TRIGGER IF NOT EXISTS notebook_search_dirty_cat_insert
        AFTER INSERT ON notebook_entry_categories
        BEGIN
            DELETE FROM notebook_search_index_state WHERE entry_id = NEW.entry_id;
        END;

        CREATE TRIGGER IF NOT EXISTS notebook_search_dirty_cat_delete
        AFTER DELETE ON notebook_entry_categories
        BEGIN
            DELETE FROM notebook_search_index_state WHERE entry_id = OLD.entry_id;
        END;
        """
    )
    has_variant_plans = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='question_variant_plans'"
    ).fetchone()
    if has_variant_plans:
        conn.executescript(
            """
            CREATE TRIGGER IF NOT EXISTS notebook_search_dirty_plan_insert
            AFTER INSERT ON question_variant_plans
            BEGIN
                DELETE FROM notebook_search_index_state WHERE entry_id = NEW.entry_id;
            END;
            CREATE TRIGGER IF NOT EXISTS notebook_search_dirty_plan_update
            AFTER UPDATE ON question_variant_plans
            BEGIN
                DELETE FROM notebook_search_index_state WHERE entry_id = NEW.entry_id;
            END;
            """
        )


def _entry_document_parts(row: sqlite3.Row, section_labels: dict[str, str]) -> dict[str, str]:
    question = str(row["question"] or "")
    try:
        opts = json.loads(row["options_json"] or "{}")
        opts_text = " ".join(f"{k}. {v}" for k, v in opts.items()) if isinstance(opts, dict) else ""
    except ValueError:
        opts_text = ""
    stem_raw = f"{question}\n{opts_text}".strip()
    answer_raw = f"{row['correct_answer'] or ''}\n{row['user_answer'] or ''}".strip()
    explanation_raw = str(row["explanation"] or "").strip()

    try:
        causes = json.loads(row["error_causes_json"] or "[]")
        if not isinstance(causes, list):
            causes = []
    except ValueError:
        causes = []
    cause_labels = " ".join(_ERROR_CAUSE_TERMS.get(str(c), str(c)) for c in causes)
    plan_text = " ".join(
        str(row[col] or "")
        for col in ("plan_summary", "plan_analysis", "plan_core_method")
        if col in row.keys() and row[col]
    )
    diagnosis_raw = "\n".join(
        part for part in (str(row["ai_judgment"] or ""), plan_text, cause_labels) if part
    ).strip()

    sec_id = str(row["textbook_section_id"] or "").strip()
    sec_title = section_labels.get(sec_id, sec_id)
    cat_names = str(row["category_names"] or "") if "category_names" in row.keys() else ""
    meta_raw = " ".join(part for part in (sec_id, sec_title, cat_names) if part).strip()

    embedding_text = "\n".join(
        part
        for part in (
            strip_question_media(stem_raw).strip(),
            f"考点章节: {sec_title}" if sec_title else "",
            f"错因特征: {cause_labels}" if cause_labels else "",
            strip_question_media(plan_text).strip()[:320],
            strip_question_media(explanation_raw).strip()[:320],
            strip_question_media(str(row["ai_judgment"] or "")).strip()[:240],
        )
        if part
    )
    digest = hashlib.sha256(
        json.dumps(
            [stem_raw, answer_raw, explanation_raw, diagnosis_raw, meta_raw],
            ensure_ascii=False,
        ).encode("utf-8")
    ).hexdigest()
    return {
        "stem_text": build_fts_field(stem_raw, include_math_hints=True),
        "answer_text": build_fts_field(answer_raw),
        "explanation_text": build_fts_field(explanation_raw, include_math_hints=True),
        "diagnosis_text": build_fts_field(diagnosis_raw, include_math_hints=True),
        "meta_text": build_fts_field(meta_raw),
        "embedding_text": embedding_text,
        "digest": digest,
    }


def sync_fts_index(conn: sqlite3.Connection) -> int:
    """Incrementally synchronize dirty or newly inserted rows into ``notebook_entries_fts``."""
    ensure_search_index(conn)
    conn.execute(
        """
        DELETE FROM notebook_entries_fts
        WHERE rowid NOT IN (SELECT id FROM notebook_entries)
        """
    )
    has_plans = (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='question_variant_plans'"
        ).fetchone()
        is not None
    )
    plan_join = "LEFT JOIN question_variant_plans vp ON vp.entry_id = n.id" if has_plans else ""
    plan_cols = (
        "COALESCE(vp.summary, '') AS plan_summary, "
        "COALESCE(vp.analysis, '') AS plan_analysis, "
        "COALESCE(vp.core_method, '') AS plan_core_method,"
        if has_plans
        else "'' AS plan_summary, '' AS plan_analysis, '' AS plan_core_method,"
    )
    dirty_rows = conn.execute(
        f"""
        SELECT n.id, n.question, n.options_json, n.user_answer, n.correct_answer,
               n.explanation, n.ai_judgment, n.error_causes_json, n.textbook_section_id,
               {plan_cols}
               COALESCE((
                   SELECT group_concat(c.name, ' ')
                   FROM notebook_entry_categories ec
                   JOIN notebook_categories c ON c.id = ec.category_id
                   WHERE ec.entry_id = n.id
               ), '') AS category_names
        FROM notebook_entries n
        LEFT JOIN notebook_search_index_state st ON st.entry_id = n.id
        {plan_join}
        WHERE st.entry_id IS NULL
        """  # nosec B608
    ).fetchall()
    if not dirty_rows:
        return 0

    section_labels = _section_labels_map()
    now = time.time()
    for row in dirty_rows:
        entry_id = int(row["id"])
        parts = _entry_document_parts(row, section_labels)
        conn.execute("DELETE FROM notebook_entries_fts WHERE rowid = ?", (entry_id,))
        conn.execute(
            """
            INSERT INTO notebook_entries_fts(
                rowid, entry_id, stem_text, answer_text, explanation_text, diagnosis_text, meta_text
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                entry_id,
                entry_id,
                parts["stem_text"],
                parts["answer_text"],
                parts["explanation_text"],
                parts["diagnosis_text"],
                parts["meta_text"],
            ),
        )
        conn.execute(
            """
            INSERT INTO notebook_search_index_state(entry_id, fts_digest, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(entry_id) DO UPDATE SET
                fts_digest = excluded.fts_digest,
                updated_at = excluded.updated_at
            """,
            (entry_id, parts["digest"], now),
        )
    conn.commit()
    return len(dirty_rows)


# ── Semantic Vector Indexing & Querying ─────────────────────────────────────

EmbedFn = Callable[[list[str], str], tuple[str, list[list[float]]]]
_custom_embedder: EmbedFn | None = None


def set_search_embedder_for_testing(embedder: EmbedFn | None) -> None:
    """Allow tests to inject a deterministic embedding function without network I/O."""
    global _custom_embedder, _last_embed_failure_at
    _custom_embedder = embedder
    _last_embed_failure_at = 0.0


def _pack_unit_vector(vec: list[float]) -> bytes:
    norm = math.sqrt(sum(float(v) * float(v) for v in vec))
    if norm <= 1e-12:
        unit = [0.0 for _ in vec]
    else:
        unit = [float(v) / norm for v in vec]
    return array("f", unit).tobytes()


def _unpack_vector(blob: bytes) -> array:
    arr = array("f")
    arr.frombytes(blob)
    return arr


def _dot_product(left: array, right: array) -> float:
    if len(left) != len(right) or not left:
        return 0.0
    return sum(a * b for a, b in zip(left, right))


def _embed_with_runtime(
    texts: list[str], *, input_type: str = "document", timeout_seconds: float = 3.0
) -> tuple[str, list[list[float]]] | None:
    """Embed texts using configured EmbeddingClient; return None when unconfigured/offline."""
    global _last_embed_failure_at
    if not texts:
        return None
    if _custom_embedder is not None:
        return _custom_embedder(texts, input_type)
    if time.monotonic() - _last_embed_failure_at < _EMBED_COOLDOWN_SECONDS:
        return None
    try:
        from deeptutor.services.embedding.client import get_embedding_client
        from deeptutor.services.embedding.config import get_embedding_config

        config = get_embedding_config()
        client = get_embedding_client(config)
    except Exception:
        return None

    async def _run() -> list[list[float]]:
        async with asyncio.timeout(timeout_seconds):
            return await client.embed(texts, input_type=input_type)

    try:
        try:
            asyncio.get_running_loop()
            in_loop = True
        except RuntimeError:
            in_loop = False

        if not in_loop:
            vectors = asyncio.run(_run())
        else:
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                vectors = pool.submit(asyncio.run, _run()).result(timeout=timeout_seconds + 0.5)
        if not vectors or not vectors[0]:
            return None
        model_key = f"{config.binding}:{config.model}:{len(vectors[0])}"
        return model_key, vectors
    except Exception as exc:
        _last_embed_failure_at = time.monotonic()
        logger.debug("Question bank semantic embedding skipped (%s)", exc)
        return None


def sync_entry_embeddings(
    conn: sqlite3.Connection, *, batch_limit: int = EMBEDDING_SYNC_BATCH_LIMIT
) -> str | None:
    """Encode unindexed or modified entries into ``notebook_entry_embeddings``.

    Returns the active ``model_key`` when embeddings are available, or ``None``
    when no embedding model is configured.
    """
    ensure_search_index(conn)
    probe_model_key: str | None = None
    if _custom_embedder is None:
        try:
            from deeptutor.services.embedding.config import get_embedding_config

            cfg = get_embedding_config()
            if not cfg.model:
                return None
        except Exception:
            return None

    has_plans = (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='question_variant_plans'"
        ).fetchone()
        is not None
    )
    plan_join = "LEFT JOIN question_variant_plans vp ON vp.entry_id = n.id" if has_plans else ""
    plan_cols = (
        "COALESCE(vp.summary, '') AS plan_summary, "
        "COALESCE(vp.analysis, '') AS plan_analysis, "
        "COALESCE(vp.core_method, '') AS plan_core_method,"
        if has_plans
        else "'' AS plan_summary, '' AS plan_analysis, '' AS plan_core_method,"
    )
    rows = conn.execute(
        f"""
        SELECT n.id, n.question, n.options_json, n.user_answer, n.correct_answer,
               n.explanation, n.ai_judgment, n.error_causes_json, n.textbook_section_id,
               {plan_cols}
               '' AS category_names,
               emb.model_key AS stored_model_key,
               emb.content_digest AS stored_digest
        FROM notebook_entries n
        LEFT JOIN sessions s ON s.id = n.session_id
        LEFT JOIN notebook_entry_embeddings emb ON emb.entry_id = n.id
        {plan_join}
        WHERE (n.session_id IS NULL OR s.deleted_at IS NULL)
        ORDER BY n.updated_at DESC, n.id DESC
        """  # nosec B608
    ).fetchall()
    if not rows:
        return None

    section_labels = _section_labels_map()
    stale: list[tuple[int, str, str]] = []
    existing_model_keys: set[str] = set()
    for row in rows:
        parts = _entry_document_parts(row, section_labels)
        text = parts["embedding_text"].strip()
        if not text:
            continue
        text_digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        if row["stored_model_key"]:
            existing_model_keys.add(str(row["stored_model_key"]))
        if row["stored_digest"] != text_digest:
            stale.append((int(row["id"]), text_digest, text))
            if len(stale) >= batch_limit:
                break

    if stale:
        embedded = _embed_with_runtime(
            [item[2] for item in stale], input_type="document", timeout_seconds=4.0
        )
        if embedded is None:
            return next(iter(existing_model_keys), None)
        probe_model_key, vectors = embedded
        now = time.time()
        for (entry_id, text_digest, _), vec in zip(stale, vectors, strict=True):
            blob = _pack_unit_vector(vec)
            conn.execute(
                """
                INSERT INTO notebook_entry_embeddings(
                    entry_id, model_key, content_digest, dim, vector_blob, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(entry_id) DO UPDATE SET
                    model_key = excluded.model_key,
                    content_digest = excluded.content_digest,
                    dim = excluded.dim,
                    vector_blob = excluded.vector_blob,
                    updated_at = excluded.updated_at
                """,
                (entry_id, probe_model_key, text_digest, len(vec), blob, now),
            )
        conn.commit()
        return probe_model_key

    return next(iter(existing_model_keys), None)


# ── Query Tokenization & RRF Fusion ─────────────────────────────────────────


def _fts_quote(token: str) -> str:
    return '"' + token.replace('"', '""') + '"'


def _extract_informative_query_terms(raw_query: str) -> list[str]:
    """Extract informative lexical and CJK bigram concepts from a search string."""
    cleaned = raw_query.strip()
    if not cleaned:
        return []
    terms: list[str] = []
    seen: set[str] = set()

    for word_match in _WORD_OR_SYMBOL_TOKEN.finditer(cleaned):
        word = word_match.group(0).casefold()
        if word in _STOP_WORDS:
            continue
        if word not in seen:
            seen.add(word)
            terms.append(word)

    # Split CJK runs on filler particles first so "不存在的圆锥曲线题" yields clean
    # phrases ("不存在", "圆锥曲线") without noisy cross-particle bigrams ("的圆", "线题").
    cjk_clauses = re.split(f"[{_STOP_CHARS}]+", cleaned)
    for clause in cjk_clauses:
        for run_match in _CJK_RUN.finditer(clause):
            run = run_match.group(0)
            if len(run) == 1:
                if run not in _STOP_CHARS and run not in seen:
                    seen.add(run)
                    terms.append(run)
                continue
            for idx in range(len(run) - 1):
                bg = run[idx : idx + 2]
                if bg not in _STOP_BIGRAMS and bg not in seen:
                    seen.add(bg)
                    terms.append(bg)
    return terms


def _is_natural_language_query(raw_query: str, terms: list[str]) -> bool:
    stripped = raw_query.strip()
    if "%" in stripped or "_" in stripped:
        if len(stripped) <= 12 and _PURE_LITERAL_QUERY.match(stripped):
            return False
    cjk_count = sum(len(m.group(0)) for m in _CJK_RUN.finditer(stripped))
    if cjk_count >= 4:
        return True
    return len(terms) >= 2 and not _PURE_LITERAL_QUERY.match(stripped)


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _exact_and_canonical_ranks(conn: sqlite3.Connection, raw_query: str) -> list[int]:
    """Rank entries matching literal substring or canonicalized math notation."""
    needle = f"%{_escape_like(raw_query.strip())}%"
    literal_rows = conn.execute(
        """
        SELECT n.id,
               (CASE WHEN n.question LIKE ? ESCAPE '\\' THEN 2 ELSE 0 END
                + CASE WHEN n.options_json LIKE ? ESCAPE '\\' THEN 1 ELSE 0 END
                + CASE WHEN n.correct_answer LIKE ? ESCAPE '\\' THEN 1 ELSE 0 END) AS hit_weight
        FROM notebook_entries n
        LEFT JOIN sessions s ON s.id = n.session_id
        WHERE (n.session_id IS NULL OR s.deleted_at IS NULL)
          AND (
              n.question LIKE ? ESCAPE '\\'
              OR n.options_json LIKE ? ESCAPE '\\'
              OR n.user_answer LIKE ? ESCAPE '\\'
              OR n.correct_answer LIKE ? ESCAPE '\\'
              OR n.explanation LIKE ? ESCAPE '\\'
              OR n.ai_judgment LIKE ? ESCAPE '\\'
          )
        ORDER BY hit_weight DESC, n.created_at DESC, n.id DESC
        """,
        (needle, needle, needle, needle, needle, needle, needle, needle, needle),
    ).fetchall()
    ranked: list[int] = [int(r["id"]) for r in literal_rows]
    seen = set(ranked)

    # Math-canonical substring match (e.g. searching \dfrac{1}{2}x^{2} finds \frac12 x^2).
    has_math_syntax = bool(re.search(r"[\\$^_{}=<>]|frac|sqrt|le|ge", raw_query))
    norm_q = normalize_math_text(raw_query)
    if has_math_syntax and len(norm_q) >= 3:
        all_rows = conn.execute(
            """
            SELECT n.id, n.question, n.options_json, n.correct_answer, n.explanation
            FROM notebook_entries n
            LEFT JOIN sessions s ON s.id = n.session_id
            WHERE (n.session_id IS NULL OR s.deleted_at IS NULL)
            ORDER BY n.created_at DESC, n.id DESC
            """
        ).fetchall()
        for row in all_rows:
            eid = int(row["id"])
            if eid in seen:
                continue
            hay = " ".join(
                normalize_math_text(str(row[col] or ""))
                for col in ("question", "options_json", "correct_answer", "explanation")
            )
            if norm_q in hay:
                seen.add(eid)
                ranked.append(eid)
    return ranked


def _fts5_ranks(
    conn: sqlite3.Connection, raw_query: str, terms: list[str], *, natural_language: bool
) -> list[int]:
    """Retrieve BM25-ranked candidates from ``notebook_entries_fts``."""
    if not terms:
        return []

    ranked: list[int] = []
    seen: set[int] = set()

    # Tier 1: strict AND over all extracted terms.
    and_expr = " AND ".join(_fts_quote(t) for t in terms[:16])
    try:
        strict_rows = conn.execute(
            """
            SELECT rowid AS id,
                   bm25(notebook_entries_fts, 0.0, 4.0, 2.0, 2.0, 2.2, 1.8) AS score
            FROM notebook_entries_fts
            WHERE notebook_entries_fts MATCH ?
            ORDER BY score ASC, rowid DESC
            LIMIT 200
            """,
            (and_expr,),
        ).fetchall()
        for row in strict_rows:
            eid = int(row["id"])
            seen.add(eid)
            ranked.append(eid)
    except sqlite3.OperationalError:
        pass

    if not natural_language or len(terms) < 2:
        return ranked

    # Tier 2: natural-language OR query with concept coverage threshold.
    capped_terms = terms[:24]
    or_expr = " OR ".join(_fts_quote(t) for t in capped_terms)
    min_matched = 2 if len(capped_terms) <= 4 else max(2, math.ceil(len(capped_terms) * 0.34))
    try:
        or_rows = conn.execute(
            """
            SELECT rowid AS id,
                   stem_text, answer_text, explanation_text, diagnosis_text, meta_text,
                   bm25(notebook_entries_fts, 0.0, 4.0, 1.5, 2.2, 2.4, 2.0) AS score
            FROM notebook_entries_fts
            WHERE notebook_entries_fts MATCH ?
            ORDER BY score ASC, rowid DESC
            LIMIT 200
            """,
            (or_expr,),
        ).fetchall()
    except sqlite3.OperationalError:
        return ranked

    for row in or_rows:
        eid = int(row["id"])
        if eid in seen:
            continue
        blob = " ".join(
            str(row[col] or "")
            for col in ("stem_text", "answer_text", "explanation_text", "diagnosis_text", "meta_text")
        ).casefold()
        matched_count = sum(1 for term in capped_terms if term in blob)
        if matched_count >= min_matched:
            seen.add(eid)
            ranked.append(eid)
    return ranked


def _vector_ranks(
    conn: sqlite3.Connection,
    raw_query: str,
    *,
    lexical_candidates: set[int],
    limit: int = 100,
) -> list[int]:
    """Embed the search query and rank entries by cosine similarity."""
    model_key = sync_entry_embeddings(conn)
    if not model_key:
        return []
    embedded = _embed_with_runtime([raw_query.strip()], input_type="query", timeout_seconds=2.5)
    if embedded is None:
        return []
    query_model_key, vectors = embedded
    if not vectors or not vectors[0]:
        return []
    q_vec = _unpack_vector(_pack_unit_vector(vectors[0]))

    stored_rows = conn.execute(
        """
        SELECT emb.entry_id, emb.vector_blob
        FROM notebook_entry_embeddings emb
        JOIN notebook_entries n ON n.id = emb.entry_id
        LEFT JOIN sessions s ON s.id = n.session_id
        WHERE emb.model_key = ?
          AND (n.session_id IS NULL OR s.deleted_at IS NULL)
        """,
        (query_model_key,),
    ).fetchall()
    if not stored_rows:
        return []

    scored: list[tuple[float, int]] = []
    for row in stored_rows:
        eid = int(row["entry_id"])
        vec = _unpack_vector(bytes(row["vector_blob"]))
        cos = _dot_product(q_vec, vec)
        # Entries already supported by FTS/literal get fused at a lower floor;
        # standalone semantic-only hits require strong semantic similarity.
        min_cos = 0.35 if eid in lexical_candidates else 0.56
        if cos >= min_cos:
            scored.append((cos, eid))

    if not scored:
        return []
    scored.sort(key=lambda pair: (-pair[0], -pair[1]))
    top_cos = scored[0][0]
    filtered = [
        eid
        for cos, eid in scored[:limit]
        if (eid in lexical_candidates) or (cos >= max(0.56, top_cos - 0.14))
    ]
    return filtered


def reciprocal_rank_fusion(
    ranked_lists: list[tuple[float, list[int]]], *, k: int = RRF_K
) -> list[int]:
    """Merge ranked ID lists with weighted Reciprocal Rank Fusion."""
    scores: dict[int, float] = {}
    best_rank: dict[int, int] = {}
    for weight, items in ranked_lists:
        if weight <= 0 or not items:
            continue
        for rank_idx, entry_id in enumerate(items, start=1):
            scores[entry_id] = scores.get(entry_id, 0.0) + (weight / (k + rank_idx))
            prev = best_rank.get(entry_id)
            if prev is None or rank_idx < prev:
                best_rank[entry_id] = rank_idx
    return sorted(
        scores.keys(),
        key=lambda eid: (-scores[eid], best_rank[eid], -eid),
    )


def hybrid_search_entry_ids(
    conn: sqlite3.Connection,
    raw_query: str,
    *,
    db_path: Path | None = None,
) -> list[int]:
    """Search the Question Bank with FTS5 + Math Canonicalization + Vector RRF."""
    del db_path
    cleaned = raw_query.strip()
    if not cleaned:
        return []

    sync_fts_index(conn)
    exact_ranks = _exact_and_canonical_ranks(conn, cleaned)

    # Pure wildcard/symbol probes (e.g. "50%", "a_b") must remain strictly literal.
    if ("%" in cleaned or "_" in cleaned) and len(cleaned) <= 12 and _PURE_LITERAL_QUERY.match(cleaned):
        return exact_ranks

    terms = _extract_informative_query_terms(cleaned)
    natural_language = _is_natural_language_query(cleaned, terms)
    fts_ranks = _fts5_ranks(conn, cleaned, terms, natural_language=natural_language)

    lexical_set = set(exact_ranks) | set(fts_ranks)
    vector_ranks = (
        _vector_ranks(conn, cleaned, lexical_candidates=lexical_set)
        if natural_language or len(cleaned) >= 4
        else []
    )

    return reciprocal_rank_fusion(
        [
            (1.25, exact_ranks),
            (1.0, fts_ranks),
            (1.0, vector_ranks),
        ]
    )


def find_similar_entry_ids(
    conn: sqlite3.Connection,
    source_entry_id: int,
    *,
    limit: int = 30,
    db_path: Path | None = None,
) -> list[int]:
    """Find similar questions in the bank using Shingle + FTS5 + Vector RRF."""
    del db_path
    sync_fts_index(conn)
    has_plans = (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='question_variant_plans'"
        ).fetchone()
        is not None
    )
    plan_join = "LEFT JOIN question_variant_plans vp ON vp.entry_id = n.id" if has_plans else ""
    plan_col = "COALESCE(vp.summary, '') AS plan_summary" if has_plans else "'' AS plan_summary"
    source = conn.execute(
        f"""
        SELECT n.id, n.question, n.options_json, n.explanation, n.ai_judgment,
               n.error_causes_json, n.textbook_section_id, n.parent_entry_id,
               {plan_col}
        FROM notebook_entries n
        LEFT JOIN sessions s ON s.id = n.session_id
        {plan_join}
        WHERE n.id = ? AND (n.session_id IS NULL OR s.deleted_at IS NULL)
        """,  # nosec B608
        (source_entry_id,),
    ).fetchone()
    if source is None:
        return []

    source_stem = str(source["question"] or "")
    source_shingles = question_shingles(source_stem)
    source_section = str(source["textbook_section_id"] or "").strip()
    source_chapter = source_section.split(".")[0] if "." in source_section else source_section
    source_root = (
        int(source["parent_entry_id"])
        if source["parent_entry_id"] is not None
        else int(source["id"])
    )
    try:
        source_causes = set(json.loads(source["error_causes_json"] or "[]"))
    except ValueError:
        source_causes = set()

    candidates = conn.execute(
        """
        SELECT n.id, n.question, n.textbook_section_id, n.error_causes_json, n.parent_entry_id
        FROM notebook_entries n
        LEFT JOIN sessions s ON s.id = n.session_id
        WHERE n.id != ?
          AND (n.session_id IS NULL OR s.deleted_at IS NULL)
          AND NOT EXISTS (
              SELECT 1
              FROM practice_pdf_sources ps
              INNER JOIN practice_pdf_imports pi ON pi.id = ps.document_id
              WHERE ps.entry_id = n.id AND pi.deleted_at IS NOT NULL
          )
        """,
        (source_entry_id,),
    ).fetchall()
    if not candidates:
        return []

    # Signal 1: Structural shingle + lineage affinity.
    shingle_scored: list[tuple[float, int]] = []
    affinity_scored: list[tuple[float, int]] = []
    qualifying: set[int] = set()

    for cand in candidates:
        cid = int(cand["id"])
        cand_root = (
            int(cand["parent_entry_id"])
            if cand["parent_entry_id"] is not None
            else cid
        )
        same_family = cand_root == source_root
        cand_shingles = question_shingles(str(cand["question"] or ""))
        sim = (
            len(source_shingles & cand_shingles) / len(source_shingles | cand_shingles)
            if source_shingles and cand_shingles
            else 0.0
        )
        if same_family or sim >= 0.25:
            shingle_scored.append((1.5 if same_family else sim, cid))
        if same_family or sim >= 0.38:
            qualifying.add(cid)

        cand_sec = str(cand["textbook_section_id"] or "").strip()
        cand_chap = cand_sec.split(".")[0] if "." in cand_sec else cand_sec
        try:
            cand_causes = set(json.loads(cand["error_causes_json"] or "[]"))
        except ValueError:
            cand_causes = set()
        affinity = 0.0
        if source_section and cand_sec == source_section:
            affinity += 2.0
            qualifying.add(cid)
        elif source_chapter and cand_chap == source_chapter:
            affinity += 1.0
            qualifying.add(cid)
        shared_causes = len(source_causes & cand_causes)
        if shared_causes:
            affinity += 0.4 * shared_causes
        if affinity > 0:
            affinity_scored.append((affinity, cid))

    shingle_scored.sort(key=lambda item: (-item[0], -item[1]))
    affinity_scored.sort(key=lambda item: (-item[0], -item[1]))
    shingle_ranks = [cid for _, cid in shingle_scored[:60]]
    affinity_ranks = [cid for _, cid in affinity_scored[:60]]

    # Signal 2: FTS5 BM25 concept similarity.
    section_labels = _section_labels_map()
    seed_text = " ".join(
        part
        for part in (
            strip_question_media(source_stem),
            str(source["plan_summary"] or ""),
            section_labels.get(source_section, ""),
            _math_concept_hints(source_stem, str(source["explanation"] or "")),
        )
        if part
    )
    fts_terms = _extract_informative_query_terms(seed_text)[:20]
    fts_ranks: list[int] = []
    if fts_terms:
        or_expr = " OR ".join(_fts_quote(t) for t in fts_terms)
        min_hits = 2 if len(fts_terms) >= 3 else 1
        try:
            fts_rows = conn.execute(
                """
                SELECT rowid AS id,
                       stem_text, explanation_text, diagnosis_text, meta_text,
                       bm25(notebook_entries_fts, 0.0, 4.0, 1.0, 2.0, 2.0, 2.0) AS score
                FROM notebook_entries_fts
                WHERE notebook_entries_fts MATCH ? AND rowid != ?
                ORDER BY score ASC, rowid DESC
                LIMIT 80
                """,
                (or_expr, source_entry_id),
            ).fetchall()
            for frow in fts_rows:
                cid = int(frow["id"])
                blob = " ".join(
                    str(frow[c] or "")
                    for c in ("stem_text", "explanation_text", "diagnosis_text", "meta_text")
                ).casefold()
                hits = sum(1 for t in fts_terms if t in blob)
                if hits >= min_hits:
                    fts_ranks.append(cid)
                    if hits >= max(2, math.ceil(len(fts_terms) * 0.25)):
                        qualifying.add(cid)
        except sqlite3.OperationalError:
            pass

    # Signal 3: Vector cosine similarity against source entry embedding.
    vector_ranks: list[int] = []
    model_key = sync_entry_embeddings(conn)
    if model_key:
        src_emb = conn.execute(
            "SELECT vector_blob FROM notebook_entry_embeddings WHERE entry_id = ? AND model_key = ?",
            (source_entry_id, model_key),
        ).fetchone()
        if src_emb is not None:
            src_vec = _unpack_vector(bytes(src_emb["vector_blob"]))
            other_embs = conn.execute(
                """
                SELECT emb.entry_id, emb.vector_blob
                FROM notebook_entry_embeddings emb
                JOIN notebook_entries n ON n.id = emb.entry_id
                LEFT JOIN sessions s ON s.id = n.session_id
                WHERE emb.model_key = ? AND emb.entry_id != ?
                  AND (n.session_id IS NULL OR s.deleted_at IS NULL)
                """,
                (model_key, source_entry_id),
            ).fetchall()
            vec_scored: list[tuple[float, int]] = []
            for erow in other_embs:
                cid = int(erow["entry_id"])
                cos = _dot_product(src_vec, _unpack_vector(bytes(erow["vector_blob"])))
                if cos >= 0.42:
                    vec_scored.append((cos, cid))
                    if cos >= 0.56:
                        qualifying.add(cid)
            vec_scored.sort(key=lambda item: (-item[0], -item[1]))
            vector_ranks = [cid for _, cid in vec_scored[:60]]

    fused = reciprocal_rank_fusion(
        [
            (1.2, shingle_ranks),
            (1.0, fts_ranks),
            (1.1, vector_ranks),
            (0.75, affinity_ranks),
        ]
    )
    return [cid for cid in fused if cid in qualifying][:limit]
