"""Kế hoạch nội dung tháng: khung cố định (mùa vụ, trụ cột, nhu cầu tìm kiếm) + ô dành cho trend.

Mặc định lập kế hoạch cho THÁNG SAU, từ ngày `plan_day` (25) của tháng hiện tại. Mỗi công ty một lần mỗi tháng,
trừ khi chạy với --force (hoặc lệnh "Lập kế hoạch tháng" có tick "Bắt buộc chạy lại").
"""

from __future__ import annotations

import calendar
import re
from datetime import date
from typing import Any

from radar.ai import prompts
from radar.ai.claude import AiRequest, ClaudeClient
from radar.models import Trend
from radar.pipeline.calendar_vn import events_in_window
from radar.store import Store

MONTHS_VI = ["", "Tháng 1", "Tháng 2", "Tháng 3", "Tháng 4", "Tháng 5", "Tháng 6", "Tháng 7", "Tháng 8", "Tháng 9", "Tháng 10", "Tháng 11", "Tháng 12"]


def target_month(today: date, plan_day: int, force: bool) -> date | None:
    if today.day >= plan_day:
        y, m = (today.year + 1, 1) if today.month == 12 else (today.year, today.month + 1)
        return date(y, m, 1)
    if force:
        return today.replace(day=1)
    return None


def posts_per_week(company: dict) -> int:
    cap = str((company.get("profile") or {}).get("production_capacity") or "").lower()
    m = re.search(r"(\d+)\s*(bài|post|video)", cap)
    if m:
        return max(1, min(21, int(m.group(1))))
    return 4


def long_trends(trends: list[Trend], industry_slug: str | None, limit: int = 25) -> list[tuple[str, Trend]]:
    """Trend hợp làm khung tháng: nhu cầu tìm kiếm và chủ đề (bền hơn hashtag/nhạc)."""
    pool = [t for t in trends if t.kind in ("query", "topic") and (t.industry_slug in (None, industry_slug)) and t.stage != "declining"]
    pool.sort(key=lambda t: -(t.velocity or 0))
    return [(f"L{i + 1}", t) for i, t in enumerate(pool[:limit])]


def build_requests(companies: list[dict], industries: dict[int, dict], trends: list[Trend], store: Store, today: date, *,
                   model: str, plan_day: int, force: bool) -> list[tuple[AiRequest, dict, date]]:
    month = target_month(today, plan_day, force)
    if not month:
        return []
    end = date(month.year, month.month, calendar.monthrange(month.year, month.month)[1])
    out = []
    for company in companies:
        if store.plan_exists(company["id"], month.isoformat()) and not force:
            continue
        industry = industries.get(company.get("industry_id"))
        events = events_in_window(month, end, (industry or {}).get("seasonal_events"))
        req = AiRequest(
            custom_id=f"plan-{company['id']}-{month.isoformat()}", purpose="plan", model=model, system=prompts.SYSTEM,
            prompt=prompts.plan_prompt(company, industry, f"{MONTHS_VI[month.month]}/{month.year}", month.isoformat(), end.isoformat(),
                                       events, long_trends(trends, (industry or {}).get("slug")), posts_per_week(company)),
            tool_name="ke_hoach", schema=prompts.PLAN_SCHEMA, max_tokens=12000, company_id=company["id"],
        )
        out.append((req, company, month))
    return out


def to_plan(result: dict | None, company: dict, month: date) -> dict[str, Any] | None:
    if not result:
        return None
    end = date(month.year, month.month, calendar.monthrange(month.year, month.month)[1])
    items = []
    for it in result.get("items", []):
        try:
            d = date.fromisoformat(str(it.get("date", ""))[:10])
        except ValueError:
            continue
        if month <= d <= end:
            items.append({**it, "date": d.isoformat(), "type": it.get("type") if it.get("type") in ("fixed", "trend_slot") else "fixed"})
    items.sort(key=lambda x: x["date"])
    return {"company_id": company["id"], "month": month.isoformat(), "summary": result.get("summary"), "pillars": result.get("pillars", []), "items": items}


def run_plans(ai: ClaudeClient, companies: list[dict], industries: dict[int, dict], trends: list[Trend], store: Store, today: date, **kw: Any) -> list[dict]:
    jobs = build_requests(companies, industries, trends, store, today, **kw)
    if not jobs:
        return []
    results = ai.run([req for req, _, _ in jobs])
    plans = []
    for req, company, month in jobs:
        plan = to_plan(results.get(req.custom_id), company, month)
        if plan:
            plans.append(plan)
            store.log_plan(company["id"], month.isoformat())
    return plans
