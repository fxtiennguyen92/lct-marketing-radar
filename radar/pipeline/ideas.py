"""Ý tưởng nội dung cho các trend điểm cao nhất của mỗi công ty (mô hình viết tốt)."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from radar.ai import prompts
from radar.ai.claude import AiRequest, ClaudeClient
from radar.pipeline.scoring import Score
from radar.store import Store

GOOD_STAGES = {"emerging", "rising", "peak", "stable"}


def pick_trends(scores: list[Score], store: Store, company_id: int, today: date, *, limit: int, min_score: float) -> list[Score]:
    """Trend điểm cao, còn hạn, chưa có ý tưởng trong 14 ngày qua."""
    since = (today - timedelta(days=14)).isoformat()
    chosen = []
    for s in sorted(scores, key=lambda s: -(s.final_score or 0)):
        if len(chosen) >= limit:
            break
        if not s.rule_pass or s.ai_score is None or (s.final_score or 0) < min_score or s.trend.stage not in GOOD_STAGES:
            continue
        if store.idea_exists_since(company_id, s.trend.key, since):
            continue
        chosen.append(s)
    return chosen


def build_requests(companies: list[dict], industries: dict[int, dict], scores: list[Score], store: Store, today: date, *,
                   model: str, limit: int, per_trend: int, min_score: float) -> list[tuple[AiRequest, dict, dict[str, Score]]]:
    out = []
    by_company: dict[int, list[Score]] = {}
    for s in scores:
        by_company.setdefault(s.company_id, []).append(s)
    for company in companies:
        chosen = pick_trends(by_company.get(company["id"], []), store, company["id"], today, limit=limit, min_score=min_score)
        if not chosen:
            continue
        refs = {f"T{i + 1}": s for i, s in enumerate(chosen)}
        industry = industries.get(company.get("industry_id"))
        req = AiRequest(
            custom_id=f"ideas-{company['id']}", purpose="ideas", model=model, system=prompts.SYSTEM,
            prompt=prompts.ideas_prompt(company, industry, [(r, s.trend) for r, s in refs.items()], per_trend),
            tool_name="y_tuong", schema=prompts.IDEAS_SCHEMA, max_tokens=8000, company_id=company["id"],
        )
        out.append((req, company, refs))
    return out


def to_ideas(result: dict | None, company: dict, refs: dict[str, Score], today: date, store: Store) -> list[dict[str, Any]]:
    ideas = []
    if not result:
        return ideas
    counter: dict[str, int] = {}
    for row in result.get("ideas", []):
        s = refs.get(str(row.get("ma", "")).strip())
        if not s or not row.get("title"):
            continue
        counter[s.trend.key] = counter.get(s.trend.key, 0) + 1
        ideas.append({
            "external_key": f"{company['id']}:{s.trend.key}:{today.isoformat()}:{counter[s.trend.key]}"[:191],
            "company_id": company["id"],
            "trend_key": s.trend.key,
            "plan_month": today.replace(day=1).isoformat(),
            "title": row["title"][:255],
            "format": row.get("format"),
            "channel": row.get("channel"),
            "hook": row.get("hook"),
            "script": row.get("script"),
            "caption": row.get("caption"),
            "hashtags": [h.lstrip("#") for h in row.get("hashtags") or []],
            "post_before": s.trend.post_before,
        })
    for key in counter:
        store.log_idea(company["id"], key, today.isoformat())
    return ideas


def run_ideas(ai: ClaudeClient, companies: list[dict], industries: dict[int, dict], scores: list[Score], store: Store, today: date, **kw: Any) -> list[dict]:
    jobs = build_requests(companies, industries, scores, store, today, **kw)
    if not jobs:
        return []
    results = ai.run([req for req, _, _ in jobs])
    ideas: list[dict] = []
    for req, company, refs in jobs:
        ideas += to_ideas(results.get(req.custom_id), company, refs, today, store)
    return ideas
