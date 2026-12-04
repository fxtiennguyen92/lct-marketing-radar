"""Lịch sự kiện marketing phổ biến tại Việt Nam, đổi sang ngày dương lịch cho một tháng cụ thể."""

from __future__ import annotations

import calendar
from datetime import date, timedelta

# Ngày âm lịch quy đổi sẵn (dương lịch)
TET = {2026: date(2026, 2, 17), 2027: date(2027, 2, 6), 2028: date(2028, 1, 26), 2029: date(2029, 2, 13), 2030: date(2030, 2, 3)}
TRUNG_THU = {2026: date(2026, 9, 25), 2027: date(2027, 9, 15), 2028: date(2028, 10, 3), 2029: date(2029, 9, 22), 2030: date(2030, 9, 12)}

FIXED = [
    ("Tết Dương lịch", 1, 1),
    ("Valentine", 2, 14),
    ("Quốc tế Phụ nữ", 3, 8),
    ("Valentine Trắng", 3, 14),
    ("Giải phóng miền Nam", 4, 30),
    ("Quốc tế Lao động", 5, 1),
    ("Quốc tế Thiếu nhi", 6, 1),
    ("Ngày Gia đình Việt Nam", 6, 28),
    ("Quốc khánh", 9, 2),
    ("Ngày Phụ nữ Việt Nam", 10, 20),
    ("Halloween", 10, 31),
    ("Ngày đôi 11/11", 11, 11),
    ("Ngày Nhà giáo Việt Nam", 11, 20),
    ("Ngày đôi 12/12", 12, 12),
    ("Giáng sinh", 12, 24),
]


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    first = date(year, month, 1)
    offset = (weekday - first.weekday()) % 7
    return first + timedelta(days=offset + 7 * (n - 1))


def events_for_year(year: int) -> list[tuple[str, date]]:
    out = [(name, date(year, m, d)) for name, m, d in FIXED]
    out.append(("Ngày của Mẹ", _nth_weekday(year, 5, 6, 2)))
    out.append(("Ngày của Cha", _nth_weekday(year, 6, 6, 3)))
    out.append(("Black Friday", _nth_weekday(year, 11, 4, 4)))
    out += [(f"Ngày đôi {m}/{m}", date(year, m, m)) for m in range(1, 11) if m not in (1,)]
    if year in TET:
        out.append(("Tết Nguyên đán", TET[year]))
        out.append(("Ông Công Ông Táo", TET[year] - timedelta(days=7)))
    if year in TRUNG_THU:
        out.append(("Trung thu", TRUNG_THU[year]))
    return out


def resolve_industry_event(event: dict, year: int) -> date | None:
    """Sự kiện của template ngành: có ngày thì dùng; không có ngày thì đoán theo tên (Tết, Trung thu) hoặc ngày 1."""
    month, day, name = int(event.get("month") or 1), event.get("day"), str(event.get("name", ""))
    if day:
        try:
            return date(year, month, int(day))
        except ValueError:
            return date(year, month, calendar.monthrange(year, month)[1])
    lowered = name.lower()
    if "tết" in lowered and year in TET:
        return TET[year]
    if "trung thu" in lowered and year in TRUNG_THU:
        return TRUNG_THU[year]
    return date(year, month, 1)


def events_in_window(start: date, end: date, industry_events: list[dict] | None = None, default_lead: int = 21) -> list[dict]:
    """Sự kiện cần chuẩn bị trong [start, end]: diễn ra trong khoảng, hoặc diễn ra ngay sau và cần chuẩn bị từ trước."""
    out: dict[tuple[str, date], dict] = {}
    for year in {start.year, end.year, end.year + 1}:
        candidates = [(n, d, default_lead, "chung") for n, d in events_for_year(year)]
        for e in industry_events or []:
            d = resolve_industry_event(e, year)
            if d:
                candidates.append((e.get("name", ""), d, int(e.get("lead_days") or default_lead), "ngành"))
        for name, d, lead, scope in candidates:
            prep_from = d - timedelta(days=lead)
            if start <= d <= end or start <= prep_from <= end or (prep_from <= start and d >= end):
                key = (name.lower(), d)
                if key not in out or scope == "ngành":
                    out[key] = {"ten": name, "ngay": d.isoformat(), "chuan_bi_tu": max(prep_from, start).isoformat(), "pham_vi": scope}
    return sorted(out.values(), key=lambda e: e["ngay"])
