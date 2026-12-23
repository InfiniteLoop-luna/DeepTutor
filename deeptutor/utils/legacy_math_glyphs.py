"""Repair the CJK-mangled math letters of legacy Chinese textbook PDFs.

A family of Chinese textbook PDFs (the 人教A版 print masters and their
re-typeset copies) draws every italic math letter from a Type0/Identity-H font
whose only Unicode map points at rare "dog radical" ideographs. Extracted text
therefore reads ``函数狔＝犳（狓）的零点`` instead of ``函数y=f(x)的零点``, while
ordinary CJK characters, digits and punctuation come through fine. Both
PyMuPDF and pdfminer decode the same wrong characters, so no parser choice
fixes it — the substitution table below is the missing piece.

The table is a fixed property of that font family: ``a``..``z``, ``A``..``Z``
and the conditional bar ``|`` were all replaced by the U+7280..U+72D8 block,
one lookalike per letter. Digits and Latin letters also arrive as *fullwidth*
forms (``１２狓`` / ``ｌｎ狓``) for the same reason, so they are folded back to
ASCII while we are here.

Repair is deliberately guarded: a document must contain several such glyphs
before anything is substituted. Ordinary Chinese prose that happens to contain
one archaic character (狀, 狅, 犪 …) is left byte-for-byte untouched, which
keeps the transform safe to run over every extracted document.
"""

from __future__ import annotations

#: Legacy glyph → the ASCII character it was drawn as.
LEGACY_MATH_GLYPHS: dict[str, str] = {
    # lowercase italic variables
    "犪": "a",
    "犫": "b",
    "犮": "c",
    "犱": "d",
    "犲": "e",
    "犳": "f",
    "犵": "g",
    "犺": "h",
    "犻": "i",
    "犼": "j",
    "犽": "k",
    "犾": "l",
    "犿": "m",
    "狀": "n",
    "狅": "o",
    "狆": "p",
    "狇": "q",
    "狉": "r",
    "狊": "s",
    "狋": "t",
    "狌": "u",
    "狏": "v",
    "狑": "w",
    "狓": "x",
    "狔": "y",
    "狕": "z",
    "狘": "|",  # set-builder / conditional bar
    # uppercase variables and named points
    "犃": "A",
    "犅": "B",
    "犆": "C",
    "犇": "D",
    "犈": "E",
    "犉": "F",
    "犌": "G",
    "犎": "H",
    "犐": "I",
    "犑": "J",
    "犓": "K",
    "犔": "L",
    "犕": "M",
    "犖": "N",
    "犗": "O",
    "犘": "P",
    "犙": "Q",
    "犚": "R",
    "犛": "S",
    "犜": "T",
    "犝": "U",
    "犞": "V",
    "犠": "W",
    "犡": "X",
    "犢": "Y",
    "犣": "Z",
}

#: Fullwidth ASCII letters and digits → ASCII. Punctuation stays fullwidth so
#: Chinese typography (，。：；（）) is not silently rewritten.
_FULLWIDTH_ASCII: dict[str, str] = {
    **{chr(0xFF10 + offset): str(offset) for offset in range(10)},
    **{chr(0xFF21 + offset): chr(ord("A") + offset) for offset in range(26)},
    **{chr(0xFF41 + offset): chr(ord("a") + offset) for offset in range(26)},
}

_LEGACY_CHARS = frozenset(LEGACY_MATH_GLYPHS)
_LEGACY_TABLE = {ord(source): target for source, target in LEGACY_MATH_GLYPHS.items()}
_FULLWIDTH_TABLE = {ord(source): target for source, target in _FULLWIDTH_ASCII.items()}

#: Minimum number of legacy glyphs before a document is treated as this
#: encoding. A real Chinese page of these textbooks carries hundreds; genuine
#: prose that happens to use one of these archaic characters carries at most
#: one, so two glyphs are already conclusive.
MIN_LEGACY_GLYPHS = 2


def count_legacy_math_glyphs(text: str) -> int:
    """Number of legacy glyphs in ``text``, stopping at the guard threshold."""
    if not text:
        return 0
    hits = 0
    for char in text:
        if char in _LEGACY_CHARS:
            hits += 1
            if hits >= MIN_LEGACY_GLYPHS:
                return hits
    return hits


def has_legacy_math_glyphs(text: str) -> bool:
    """Whether ``text`` looks like it came from this legacy font encoding."""
    return count_legacy_math_glyphs(text) >= MIN_LEGACY_GLYPHS


def translate_legacy_math_glyphs(text: str) -> str:
    """Unconditionally rewrite legacy glyphs and fullwidth ASCII in ``text``.

    Use only once the document (or block) has already been identified as this
    encoding, e.g. when repairing the rest of a structure whose markdown body
    triggered :func:`has_legacy_math_glyphs`.
    """
    if not text:
        return text
    return text.translate(_LEGACY_TABLE).translate(_FULLWIDTH_TABLE)


def repair_legacy_math_glyphs(text: str) -> str:
    """Repair ``text`` when it carries the legacy textbook glyph encoding."""
    if not text or not has_legacy_math_glyphs(text):
        return text
    return translate_legacy_math_glyphs(text)


def has_any_legacy_glyph(text: str) -> bool:
    """Whether ``text`` contains at least one legacy glyph (cheap block probe)."""
    return bool(text) and any(char in _LEGACY_CHARS for char in text)


__all__ = [
    "LEGACY_MATH_GLYPHS",
    "MIN_LEGACY_GLYPHS",
    "count_legacy_math_glyphs",
    "has_any_legacy_glyph",
    "has_legacy_math_glyphs",
    "repair_legacy_math_glyphs",
    "translate_legacy_math_glyphs",
]
