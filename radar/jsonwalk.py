"""Tìm dữ liệu trong JSON không rõ cấu trúc.

Các trang như Creative Center hay Ad Library đổi cấu trúc JSON thường xuyên. Thay vì đi theo một đường dẫn
cố định (dễ gãy), ta duyệt cả cây và nhặt mọi object có các khoá nhận diện, ví dụ "ad_archive_id".
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from typing import Any


def walk(obj: Any) -> Iterator[Any]:
    stack = [obj]
    while stack:
        cur = stack.pop()
        yield cur
        if isinstance(cur, dict):
            stack.extend(reversed(list(cur.values())))
        elif isinstance(cur, list):
            stack.extend(reversed(cur))


def find_dicts(obj: Any, predicate: Callable[[dict], bool]) -> list[dict]:
    return [d for d in walk(obj) if isinstance(d, dict) and predicate(d)]


def has_keys(*keys: str) -> Callable[[dict], bool]:
    return lambda d: all(k in d for k in keys)


def has_any(*keys: str) -> Callable[[dict], bool]:
    return lambda d: any(k in d for k in keys)


def unique_by(items: list[dict], key: Callable[[dict], Any]) -> list[dict]:
    seen: set = set()
    out = []
    for item in items:
        k = key(item)
        if k in seen or k is None:
            continue
        seen.add(k)
        out.append(item)
    return out


def parse_json_lenient(text: str) -> list[Any]:
    """Đọc JSON có tiền tố chống XSSI (")]}'"), "for (;;);" hoặc nhiều object nối nhau (Facebook GraphQL)."""
    text = text.strip()
    for prefix in (")]}',", ")]}'", "for (;;);"):
        if text.startswith(prefix):
            text = text[len(prefix):].strip()
    try:
        return [json.loads(text)]
    except json.JSONDecodeError:
        pass
    out = []
    decoder = json.JSONDecoder()
    i = 0
    while i < len(text):
        while i < len(text) and text[i] in " \r\n\t":
            i += 1
        if i >= len(text):
            break
        try:
            obj, end = decoder.raw_decode(text, i)
        except json.JSONDecodeError:
            break
        out.append(obj)
        i = end
    return out


def get(obj: Any, path: str, default: Any = None) -> Any:
    """get(d, "snapshot.body.text")"""
    cur = obj
    for part in path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            return default
    return cur


def to_number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(str(value).replace(",", "").strip())
    except ValueError:
        return None
