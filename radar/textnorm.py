"""Chuẩn hoá tiếng Việt: bỏ dấu, gộp biến thể hashtag (#dưỡngda, #duongda, #DuongDa → duongda)."""

from __future__ import annotations

import re
import unicodedata

_NON_ALNUM = re.compile(r"[^0-9a-z]+")
_SPACES = re.compile(r"\s+")


def strip_accents(text: str) -> str:
    text = text.replace("đ", "d").replace("Đ", "D")
    nfkd = unicodedata.normalize("NFD", text)
    return "".join(c for c in nfkd if unicodedata.category(c) != "Mn")


def norm_key(text: str) -> str:
    """Khoá so khớp: chữ thường, không dấu, bỏ mọi ký tự không phải chữ/số. "#Dưỡng Da" → "duongda"."""
    return _NON_ALNUM.sub("", strip_accents(text).lower())


def norm_phrase(text: str) -> str:
    """Cụm từ đã chuẩn hoá nhưng giữ khoảng trắng: "Kem  Chống Nắng!" → "kem chong nang"."""
    return _SPACES.sub(" ", _NON_ALNUM.sub(" ", strip_accents(text).lower())).strip()


def contains_term(haystack: str, term: str) -> bool:
    """Có chứa cụm từ (so sánh không dấu, theo ranh giới từ)."""
    h = f" {norm_phrase(haystack)} "
    t = norm_phrase(term)
    if not t:
        return False
    return f" {t} " in h or norm_key(term) == norm_key(haystack)


def tag(text: str) -> str:
    """Bỏ dấu # đầu, giữ nguyên chữ để hiển thị."""
    return text.strip().lstrip("#").strip()
