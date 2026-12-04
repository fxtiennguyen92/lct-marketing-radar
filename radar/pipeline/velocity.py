"""Tốc độ tăng, giai đoạn vòng đời và hạn đăng — tính bằng code, không dùng AI.

velocity = (trung bình đoạn gần nhất − trung bình đoạn trước) / trung bình đoạn trước
  +0.5 nghĩa là tăng 50%.
Giai đoạn:
  emerging  mới xuất hiện (≤ 7 ngày) và đang tăng        → nên làm trong 7 ngày
  rising    tăng rõ, điểm cuối vẫn còn tăng             → 5 ngày
  peak      đã tăng nhiều nhưng bắt đầu chững/giảm nhẹ  → 2 ngày, cân nhắc
  stable    đi ngang
  declining giảm rõ                                     → bỏ qua
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

POST_WINDOW = {"emerging": 7, "rising": 5, "peak": 2}


def compute(points: dict[str, float], first_seen: datetime | None, today: date) -> tuple[float | None, str | None, str | None]:
    """→ (velocity, stage, post_before)"""
    values = [v for _, v in sorted(points.items())]
    is_new = first_seen is not None and (today - first_seen.date()).days <= 7

    if len(values) < 2:
        stage = "emerging" if is_new else "stable"
        return None, stage, _post_before(stage, today)

    k = max(1, min(7, len(values) // 4))
    recent = values[-k:]
    earlier = values[:-k]
    base = sum(earlier) / len(earlier)
    rec = sum(recent) / len(recent)
    velocity = (rec - base) / max(abs(base), 1e-9) if base != 0 else (1.0 if rec > 0 else 0.0)
    velocity = max(-1.0, min(10.0, velocity))
    last_delta = values[-1] - values[-2]
    peak = max(values)

    if velocity >= 0.25:
        if last_delta < 0 and values[-1] < peak * 0.95:
            stage = "peak"
        else:
            stage = "emerging" if is_new else "rising"
    elif velocity <= -0.2:
        stage = "declining"
    elif rec >= 0.9 * peak and peak > base * 1.3:
        stage = "peak"
    else:
        stage = "stable"
    return round(velocity, 4), stage, _post_before(stage, today)


def from_rise_percent(percent: float, first_seen: datetime | None, today: date) -> tuple[float, str, str | None]:
    """Truy vấn "tăng mạnh" của Google Trends chỉ có % tăng, không có chuỗi số liệu."""
    velocity = round(min(percent, 5000.0) / 100.0, 4)
    is_new = first_seen is not None and (today - first_seen.date()).days <= 7
    stage = "emerging" if is_new and velocity >= 1 else ("rising" if velocity >= 0.5 else "stable")
    return velocity, stage, _post_before(stage, today)


def _post_before(stage: str | None, today: date) -> str | None:
    days = POST_WINDOW.get(stage or "")
    return (today + timedelta(days=days)).isoformat() if days else None
