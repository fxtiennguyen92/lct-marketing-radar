"""Chấm điểm trend cho từng công ty, 3 bước:

1. Luật (rẻ): đúng ngành hoặc trend chung, không dính từ cấm / chủ đề tránh / loại trừ, chưa bị khách bỏ qua.
2. Độ tương đồng (rẻ): embedding hồ sơ doanh nghiệp vs trend, cộng giai đoạn vòng đời và khớp từ khoá.
   → điểm nền (base_score, 0–1)
3. AI (đắt hơn, chỉ top N mỗi công ty): relevance, fit, risk, reason.
   → điểm cuối = 0.35 × nền + 0.65 × AI (trừ 10% nếu có rủi ro)
Trend không được AI chấm có điểm cuối = 0.35 × nền (luôn xếp dưới trend đã chấm).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from radar.ai import prompts
from radar.ai.claude import AiRequest, ClaudeClient
from radar.models import Trend
from radar.pipeline.embeddings import Embedder, cosine
from radar.textnorm import contains_term, norm_key

STAGE_WEIGHT = {"emerging": 1.0, "rising": 0.9, "peak": 0.5, "stable": 0.35, "declining": 0.05, None: 0.4}


@dataclass
class Score:
    company_id: int
    trend: Trend
    rule_pass: bool = True
    rule_note: str | None = None
    similarity: float | None = None
    base_score: float | None = None
    ai_score: float | None = None
    ai_reason: str | None = None
    ai_risk: str | None = None
    final_score: float | None = None

    def to_api(self) -> dict[str, Any]:
        return {
            "company_id": self.company_id, "trend_key": self.trend.key, "rule_pass": self.rule_pass, "rule_note": self.rule_note,
            "similarity": _r(self.similarity), "base_score": _r(self.base_score), "ai_score": _r(self.ai_score),
            "ai_reason": self.ai_reason, "ai_risk": self.ai_risk or None, "final_score": _r(self.final_score),
        }


def _r(v: float | None) -> float | None:
    return round(v, 4) if v is not None else None


def company_text(company: dict, industry: dict | None, keywords: list[str]) -> str:
    p = company.get("profile") or {}
    parts = [company.get("name"), p.get("industry"), p.get("niche"), p.get("products"), p.get("usp"), p.get("audience"),
             p.get("region"), (industry or {}).get("name"), ", ".join(company.get("brand_keywords") or []), ", ".join(keywords)]
    return " · ".join(str(x) for x in parts if x)


def rule_check(trend: Trend, company: dict, industry: dict | None, excludes: list[str], feedback: dict[str, str]) -> tuple[bool, str | None]:
    slug = (industry or {}).get("slug")
    if trend.industry_slug and slug and trend.industry_slug != slug:
        return False, "Khác ngành"
    if trend.industry_slug and not slug:
        return False, "Công ty chưa chọn ngành, trend thuộc ngành cụ thể"
    if feedback.get(trend.key) in ("skipped", "irrelevant"):
        return False, "Khách đã bỏ qua trend này"
    banned = list((industry or {}).get("banned_terms") or []) + list((company.get("profile") or {}).get("forbidden_topics") or [])
    for term in banned + excludes:
        if contains_term(trend.label, term):
            return False, f"Chứa từ cần tránh: {term}"
    if trend.stage == "declining":
        return False, "Trend đang giảm"
    return True, None


def score_company(company: dict, industry: dict | None, trends: list[Trend], embedder: Embedder, *,
                  keywords: list[str], excludes: list[str], pinned: set[str]) -> list[Score]:
    feedback = {f["trend_key"]: f["status"] for f in company.get("feedback") or []}
    used_topics = {f.get("topic") for f in company.get("feedback") or [] if f["status"] == "used" and f.get("topic")}
    skipped_topics = {f.get("topic") for f in company.get("feedback") or [] if f["status"] in ("skipped", "irrelevant") and f.get("topic")}

    scores = [Score(company["id"], t) for t in trends]
    candidates = []
    for s in scores:
        s.rule_pass, s.rule_note = rule_check(s.trend, company, industry, excludes, feedback)
        if s.rule_pass or s.trend.key in pinned:
            s.rule_pass = True
            candidates.append(s)
    if not candidates:
        return scores

    vectors = embedder.embed([company_text(company, industry, keywords)] + [s.trend.text() for s in candidates])
    profile_vec, trend_vecs = vectors[0], vectors[1:]
    sims = [cosine(profile_vec, v) for v in trend_vecs]
    top_sim = max(sims) or 1.0
    kw_keys = {norm_key(k) for k in keywords if k}

    for s, sim in zip(candidates, sims):
        s.similarity = sim
        rel_sim = max(0.0, sim / top_sim) if top_sim > 0 else 0.0
        hit = 1.0 if any(k and (k in norm_key(s.trend.label) or norm_key(s.trend.label) in k) for k in kw_keys) else 0.0
        base = 0.45 * rel_sim + 0.3 * STAGE_WEIGHT.get(s.trend.stage, 0.4) + 0.25 * hit
        if s.trend.key in pinned:
            base += 0.2
        if s.trend.topic and s.trend.topic in used_topics:
            base += 0.1
        if s.trend.topic and s.trend.topic in skipped_topics:
            base -= 0.15
        s.base_score = max(0.0, min(1.0, base))
        s.final_score = 0.35 * s.base_score
    return scores


def ai_requests(company: dict, industry: dict | None, scores: list[Score], model: str, top_n: int) -> tuple[AiRequest | None, dict[str, Score]]:
    ranked = sorted((s for s in scores if s.rule_pass and s.base_score is not None), key=lambda s: -s.base_score)[:top_n]
    if not ranked:
        return None, {}
    refs = {f"T{i + 1}": s for i, s in enumerate(ranked)}
    req = AiRequest(
        custom_id=f"score-{company['id']}", purpose="score", model=model, system=prompts.SYSTEM,
        prompt=prompts.score_prompt(company, industry, [(r, s.trend) for r, s in refs.items()]),
        tool_name="cham_diem", schema=prompts.SCORE_SCHEMA, max_tokens=4000, company_id=company["id"],
    )
    return req, refs


def apply_ai(result: dict | None, refs: dict[str, Score]) -> int:
    if not result:
        return 0
    n = 0
    for row in result.get("scores", []):
        s = refs.get(str(row.get("ma", "")).strip())
        if not s:
            continue
        rel = float(row.get("relevance") or 0)
        fit = float(row.get("fit") or 0)
        s.ai_score = round(0.6 * rel + 0.4 * fit, 2)
        s.ai_reason = row.get("reason")
        s.ai_risk = (row.get("risk") or "").strip() or None
        final = 0.35 * (s.base_score or 0) + 0.65 * (s.ai_score / 10)
        if s.ai_risk:
            final *= 0.9
        s.final_score = round(min(1.0, final), 4)
        n += 1
    return n


def run_scoring(companies: list[dict], industries: dict[int, dict], trends: list[Trend], embedder: Embedder, ai: ClaudeClient | None,
                *, model: str, top_n: int, keywords_for, excludes_for, pinned: set[str]) -> list[Score]:
    all_scores: list[Score] = []
    pending: list[tuple[AiRequest, dict[str, Score]]] = []
    for company in companies:
        industry = industries.get(company.get("industry_id"))
        scores = score_company(company, industry, trends, embedder, keywords=keywords_for(company), excludes=excludes_for(company), pinned=pinned)
        all_scores += scores
        if ai and ai.configured:
            req, refs = ai_requests(company, industry, scores, model, top_n)
            if req:
                pending.append((req, refs))
    if pending and ai:
        results = ai.run([r for r, _ in pending])
        for req, refs in pending:
            apply_ai(results.get(req.custom_id), refs)
    return all_scores
