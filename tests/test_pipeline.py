import json
from datetime import date, datetime, timedelta

import httpx

from radar.ai.claude import AiRequest, ClaudeClient
from radar.models import RawItem
from radar.pipeline import plans as plans_step
from radar.pipeline.calendar_vn import events_in_window
from radar.pipeline.embeddings import Embedder, cluster_topics, lexical_vector, cosine
from radar.pipeline.ideas import run_ideas
from radar.pipeline.normalize import build_trends
from radar.pipeline.scoring import run_scoring
from tests.conftest import TZ, now, tool_response, web_config


def raw(source, kind, key, payload, *, days_ago=0, metric=None, industry="fnb", title=None):
    return RawItem(source=source, kind=kind, external_key=key, collected_at=now() - timedelta(days=days_ago), payload=payload,
                   title=title, metric=metric, industry_slug=industry)


def sample_items():
    base = int(datetime(2026, 11, 20, tzinfo=TZ).timestamp())
    series = [{"time": base + 86400 * i, "value": v} for i, v in enumerate([0.1, 0.1, 0.12, 0.1, 0.15, 0.2, 0.4, 0.7, 0.9, 1.0])]
    return [
        raw("creative_center", "hashtag", "VN:7:all:1", {"hashtag_name": "BánhKem", "video_views": 50000, "rank": 2, "trend": series, "_period": 7}, metric=50000),
        raw("tiktok", "hashtag_stats", "banhkem", {"tag": "banhkem", "view_count": 1000}, metric=1000, days_ago=2),
        raw("google_trends", "rising_query", "VN:bánh kem:bánh kem bắp", {"seed": "bánh kem", "query": "bánh kem bắp", "value": 300}, metric=300),
        raw("autocomplete", "google", "bánh kem:bánh kem bắp", {"seed": "bánh kem", "suggestion": "Bánh kem bắp", "is_new": True}),
        raw("autocomplete", "google", "bánh kem:bánh kem dâu", {"seed": "bánh kem", "suggestion": "bánh kem dâu", "is_new": False}),
        raw("creative_center", "hashtag", "VN:7:all:9", {"hashtag_name": "codobac", "video_views": 99}, industry=None),
        raw("ad_library", "ad", "987", {"page_name": "Tiệm Mai"}),
    ]


def test_build_trends_merges_sources():
    trends = {t.key: t for t in build_trends(sample_items(), date(2026, 12, 4), {"fnb": "Ăn uống"})}
    hashtag = trends["tt_hashtag:banhkem"]
    assert set(hashtag.sources) == {"creative_center", "tiktok"}
    assert hashtag.stage in ("rising", "emerging") and hashtag.velocity > 1
    assert len(hashtag.raw_refs) == 2 and hashtag.meta["industry_name"] == "Ăn uống"
    query = trends["q:banhkembap"]
    assert set(query.sources) == {"google_trends", "autocomplete"} and query.meta["signals"] == ["google_rising", "new_suggestion:google"]
    assert "q:banhkemdau" not in trends  # gợi ý cũ không phải trend
    assert all(not k.startswith("ad") for k in trends)  # quảng cáo chỉ là dữ liệu thô


def test_build_trends_hidden_and_excluded():
    keys = {t.key for t in build_trends(sample_items(), date(2026, 12, 4), hidden={"q:banhkembap"}, excluded=lambda label: "codobac" in label)}
    assert "q:banhkembap" not in keys and "tt_hashtag:codobac" not in keys


def test_lexical_embeddings_and_topics(settings, store):
    assert cosine(lexical_vector("bánh kem bắp"), lexical_vector("banh kem bap")) > 0.99
    e = Embedder(settings, store)
    assert e.provider == "lexical"
    labels = ["#banhkem", "#banhkembap", "#skincare"]
    topics = cluster_topics(labels, e.embed(labels), [3, 1, 1], 0.45)
    assert topics[0] == topics[1] == "banhkem" and topics[2] is None


def ai_client(settings, store, handler, calls=None):
    return ClaudeClient(settings, store, "run-1", (calls.append if calls is not None else None), transport=httpx.MockTransport(handler), sleep=lambda s: None)


def test_scoring_rules_similarity_and_ai(settings, store):
    trends = build_trends(sample_items(), date(2026, 12, 4), {"fnb": "Ăn uống"})
    trends.append(build_trends([raw("creative_center", "hashtag", "x", {"hashtag_name": "kemchongnang"}, industry="my-pham")], date(2026, 12, 4))[0])
    calls: list = []

    def handler(req):
        body = json.loads(req.content)
        refs = json.loads(body["messages"][0]["content"].split("<trend>\n", 1)[1].split("\n</trend>")[0])
        return httpx.Response(200, json=tool_response("cham_diem", {"scores": [
            {"ma": r["ma"], "relevance": 9 if "bap" in r["ten"].lower() or "bắp" in r["ten"] else 3, "fit": 8, "reason": "ok", "risk": ""} for r in refs]}))

    cfg = web_config()
    scores = run_scoring(cfg["companies"], {i["id"]: i for i in cfg["industries"]}, trends, Embedder(settings, store), ai_client(settings, store, handler, calls),
                         model="claude-haiku-5-5", top_n=10, keywords_for=lambda c: ["bánh kem", "bánh kem bắp"], excludes_for=lambda c: ["cờ bạc"], pinned=set())
    by_key = {s.trend.key: s for s in scores}
    assert not by_key["tt_hashtag:kemchongnang"].rule_pass and by_key["tt_hashtag:kemchongnang"].rule_note == "Khác ngành"
    best = max((s for s in scores if s.rule_pass), key=lambda s: s.final_score)
    assert best.trend.key == "q:banhkembap" and best.ai_score == 8.6
    assert calls and calls[0]["purpose"] == "score" and calls[0]["cost_usd"] == round((100 * 1 + 50 * 5) / 1_000_000, 6)


def test_feedback_excludes_skipped_trend(settings, store):
    trends = build_trends(sample_items(), date(2026, 12, 4))
    cfg = web_config()
    cfg["companies"][0]["feedback"] = [{"trend_key": "q:banhkembap", "kind": "query", "topic": None, "status": "irrelevant"}]
    scores = run_scoring(cfg["companies"], {i["id"]: i for i in cfg["industries"]}, trends, Embedder(settings, store), None,
                         model="m", top_n=5, keywords_for=lambda c: [], excludes_for=lambda c: [], pinned=set())
    s = next(s for s in scores if s.trend.key == "q:banhkembap")
    assert not s.rule_pass and "bỏ qua" in s.rule_note


def test_ideas_from_top_scores(settings, store):
    trends = build_trends(sample_items(), date(2026, 12, 4))
    cfg = web_config()
    industries = {i["id"]: i for i in cfg["industries"]}

    def handler(req):
        body = json.loads(req.content)
        if body["tool_choice"]["name"] == "cham_diem":
            return httpx.Response(200, json=tool_response("cham_diem", {"scores": [{"ma": "T1", "relevance": 10, "fit": 10, "reason": "rất hợp"}]}))
        return httpx.Response(200, json=tool_response("y_tuong", {"ideas": [
            {"ma": "T1", "title": "Bánh kem bắp 15 giây", "format": "Video 15s", "channel": "TikTok", "hook": "Bạn thử chưa?", "script": "Cảnh 1", "caption": "Ngon", "hashtags": ["#banhkem"]},
            {"ma": "T9", "title": "Không tồn tại", "format": "", "channel": "", "hook": "", "script": "", "caption": "", "hashtags": []},
        ]}))

    ai = ai_client(settings, store, handler)
    scores = run_scoring(cfg["companies"], industries, trends, Embedder(settings, store), ai, model="claude-haiku-5-5", top_n=1,
                         keywords_for=lambda c: ["bánh kem bắp"], excludes_for=lambda c: [], pinned=set())
    ideas = run_ideas(ai, cfg["companies"], industries, scores, store, date(2026, 12, 4), model="claude-sonnet-5-5", limit=3, per_trend=2, min_score=0.5)
    assert len(ideas) == 1 and ideas[0]["hashtags"] == ["banhkem"] and ideas[0]["company_id"] == 10
    # Lần sau trong 14 ngày không tạo lại ý tưởng cho cùng trend
    assert run_ideas(ai, cfg["companies"], industries, scores, store, date(2026, 12, 5), model="m", limit=3, per_trend=2, min_score=0.5) == []


def test_monthly_plan(settings, store):
    cfg = web_config()
    industries = {i["id"]: i for i in cfg["industries"]}
    seen = {}

    def handler(req):
        body = json.loads(req.content)
        seen["prompt"] = body["messages"][0]["content"]
        return httpx.Response(200, json=tool_response("ke_hoach", {"summary": "Tháng 1 tập trung Tết", "pillars": [{"name": "Sản phẩm", "share": 60}],
                                                                     "items": [{"date": "2027-01-05", "channel": "TikTok", "title": "Video", "type": "fixed"},
                                                                               {"date": "2027-02-01", "channel": "TikTok", "title": "Ngoài tháng", "type": "fixed"},
                                                                               {"date": "2027-01-10", "channel": "TikTok", "title": "Ô trend", "type": "trend_slot"}]}))

    ai = ai_client(settings, store, handler)
    assert plans_step.run_plans(ai, cfg["companies"], industries, [], store, date(2026, 12, 4), model="m", plan_day=25, force=False) == []
    plans = plans_step.run_plans(ai, cfg["companies"], industries, [], store, date(2026, 12, 26), model="m", plan_day=25, force=False)
    assert plans[0]["month"] == "2027-01-01" and [i["title"] for i in plans[0]["items"]] == ["Video", "Ô trend"]
    assert "Tết Nguyên đán" in seen["prompt"] and "khoảng 3 bài mỗi tuần" in seen["prompt"]
    assert plans_step.run_plans(ai, cfg["companies"], industries, [], store, date(2026, 12, 27), model="m", plan_day=25, force=False) == []


def test_calendar_window():
    events = events_in_window(date(2027, 1, 1), date(2027, 1, 31), [{"name": "Valentine bánh", "month": 2, "day": 14, "lead_days": 30}])
    names = [e["ten"] for e in events]
    assert "Tết Nguyên đán" in names and "Valentine bánh" in names and "Tết Dương lịch" in names
    assert "Giáng sinh" not in names


def test_claude_batch_flow(settings, store):
    settings.use_batch = True
    settings.batch_poll_seconds = 0
    state = {"polls": 0}

    def handler(req):
        if req.method == "POST" and req.url.path == "/v1/messages/batches":
            assert len(json.loads(req.content)["requests"]) == 2
            return httpx.Response(200, json={"id": "b1", "processing_status": "in_progress"})
        if req.url.path == "/v1/messages/batches/b1":
            state["polls"] += 1
            return httpx.Response(200, json={"id": "b1", "processing_status": "ended", "results_url": "https://api.anthropic.com/v1/messages/batches/b1/results"})
        if req.url.path.endswith("/results"):
            lines = [{"custom_id": "a", "result": {"type": "succeeded", "message": tool_response("t", {"ok": 1})}},
                     {"custom_id": "b", "result": {"type": "errored", "error": {"type": "overloaded"}}}]
            return httpx.Response(200, text="\n".join(json.dumps(x) for x in lines))
        return httpx.Response(404)

    calls: list = []
    ai = ai_client(settings, store, handler, calls)
    reqs = [AiRequest(custom_id=c, purpose="score", model="claude-haiku-5-5", system="s", prompt="p", tool_name="t", schema={"type": "object"}) for c in ("a", "b")]
    out = ai.run(reqs)
    assert out == {"a": {"ok": 1}, "b": None}
    assert [c["status"] for c in calls] == ["ok", "errored"] and calls[0]["batch"] and calls[0]["cost_usd"] == round((100 + 250) / 1_000_000 * 0.5, 6)
