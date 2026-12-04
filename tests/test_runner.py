import json

import httpx

from radar.ai.claude import ClaudeClient
from radar.collectors.base import Collector
from radar.daemon import due_slots, serve
from radar.runner import Runner
from radar.web import WebClient
from tests.conftest import FakeWeb, now, tool_response, web_config


class FakeCollector(Collector):
    name = "fake"
    source = "google_trends"

    def collect(self):
        self.ctx.notes["keywords_done"] = 1
        yield self.item("rising_query", "VN:bánh kem:bánh kem bắp", {"seed": "bánh kem", "query": "bánh kem bắp", "value": 400}, title="bánh kem bắp", metric=400, industry_slug="fnb")
        yield self.item("interest", "VN:bánh kem", {"keyword": "bánh kem", "points": [{"date": f"2026-11-{d:02d}", "value": v} for d, v in zip(range(20, 30), [10, 10, 10, 12, 11, 12, 20, 30, 45, 60])]}, title="bánh kem", metric=60, industry_slug="fnb")


class BrokenCollector(Collector):
    name = "broken"
    source = "news"

    def collect(self):
        raise RuntimeError("trang đổi cấu trúc")
        yield  # pragma: no cover


def ai_handler(req):
    body = json.loads(req.content)
    tool = body["tool_choice"]["name"]
    if tool == "cham_diem":
        refs = json.loads(body["messages"][0]["content"].split("<trend>\n", 1)[1].split("\n</trend>")[0])
        return httpx.Response(200, json=tool_response(tool, {"scores": [{"ma": r["ma"], "relevance": 9, "fit": 8, "reason": "hợp"} for r in refs]}))
    if tool == "y_tuong":
        return httpx.Response(200, json=tool_response(tool, {"ideas": [{"ma": "T1", "title": "Ý tưởng", "format": "Video", "channel": "TikTok", "hook": "h", "script": "s", "caption": "c", "hashtags": ["a"]}]}))
    return httpx.Response(200, json=tool_response(tool, {"summary": "s", "pillars": [], "items": [{"date": "2027-01-03", "channel": "TikTok", "title": "x", "type": "fixed"}]}))


def make_runner(settings, store, fake):
    settings.collectors = {"fake": {"enabled": True}, "broken": {"enabled": True}}
    web = WebClient(settings.web_url, settings.secret, store, transport=httpx.MockTransport(fake))
    return Runner(settings, store, web, registry={"fake": FakeCollector, "broken": BrokenCollector},
                  ai_factory=lambda run_uuid, on_call: ClaudeClient(settings, store, run_uuid, on_call, transport=httpx.MockTransport(ai_handler), sleep=lambda s: None))


def test_full_run_sends_everything_in_order(settings, store):
    fake = FakeWeb(settings.secret, web_config())
    result = make_runner(settings, store, fake).run(mode="all")

    assert result["status"] == "partial"  # collector "broken" lỗi nhưng phần còn lại vẫn chạy
    order = fake.endpoints()
    assert order[0] == "/runs" and order[1] == "/config"
    for a, b in [("/raw-items", "/trends"), ("/trends", "/scores"), ("/scores", "/ideas"), ("/ideas", "/ai-calls")]:
        assert order.index(a) < order.index(b), (a, b, order)
    assert order[-1] == "/runs"

    raw = fake.payloads("/raw-items", "items")
    assert {r["kind"] for r in raw} == {"rising_query", "interest"} and all(r["industry_slug"] == "fnb" for r in raw)
    trends = {t["key"]: t for t in fake.payloads("/trends", "trends")}
    assert trends["gt:banhkem"]["stage"] in ("rising", "emerging") and trends["gt:banhkem"]["raw_refs"][0]["source"] == "google_trends"
    scores = fake.payloads("/scores", "scores")
    assert scores and all(s["company_id"] == 10 for s in scores) and max(s["final_score"] for s in scores) > 0.5
    assert fake.payloads("/ideas", "ideas")[0]["company_id"] == 10
    assert {c["purpose"] for c in fake.payloads("/ai-calls", "calls")} == {"score", "ideas"}

    final = fake.calls[-1][2]
    steps = {s["step"]: s for s in final["steps"]}
    assert steps["collect:fake"]["status"] == "ok" and steps["collect:fake"]["records"] == 2 and steps["collect:fake"]["meta"] == {"keywords_done": 1}
    assert steps["collect:broken"]["status"] == "error" and "trang đổi cấu trúc" in steps["collect:broken"]["error"]
    assert final["status"] == "partial" and final["summary"]["ai_calls"] == 2
    assert store.raw_count() == 2


def test_outbox_keeps_data_when_web_is_down(settings, store):
    fake = FakeWeb(settings.secret, web_config())
    down = {"on": True}

    def flaky(req):
        if down["on"] and req.url.path.endswith(("/raw-items", "/trends")):
            return httpx.Response(503, text="bảo trì")
        return fake(req)

    runner = make_runner(settings, store, flaky)
    import radar.web as webmod

    orig_sleep = webmod.time.sleep
    webmod.time.sleep = lambda s: None
    try:
        runner.run(mode="collect")
        assert len(store.outbox_pending()) >= 1
        down["on"] = False
        sent, failed = runner.web.flush()
        assert failed == 0 and sent >= 1 and not store.outbox_pending()
        assert fake.payloads("/raw-items", "items")
    finally:
        webmod.time.sleep = orig_sleep


def test_without_api_key_ai_steps_are_skipped(settings, store):
    settings.anthropic_api_key = None
    fake = FakeWeb(settings.secret, web_config())
    runner = make_runner(settings, store, fake)
    runner.run(mode="collect")
    result = runner.run(mode="pipeline")
    steps = {s["step"]: s for s in fake.calls[-1][2]["steps"]}
    assert steps["pipeline:ideas"]["status"] == "skipped" and "/scores" in fake.endpoints()
    assert result["status"] == "success"


def test_dry_run_writes_files(settings, store):
    settings.dry_run = True
    fake = FakeWeb(settings.secret, web_config())
    runner = make_runner(settings, store, fake)
    runner.web.dry_run = True
    runner.web.dry_dir = settings.data_dir / "dry-run"
    runner.run(mode="collect")
    assert any("raw-items" in p.name for p in (settings.data_dir / "dry-run").iterdir())
    assert fake.endpoints() == ["/config"]


def test_daemon_runs_commands_and_schedule(settings, store):
    settings.schedule = ["06:30"]
    fake = FakeWeb(settings.secret, web_config())
    fake.commands = [{"id": 7, "type": "collect", "params": {"collector": "fake"}}]
    runner = make_runner(settings, store, fake)
    serve(runner, scheduled=False, once=True)
    finish = [d for _, e, d in fake.calls if e == "/commands/7/finish"]
    assert finish and finish[0]["status"] == "done" and finish[0]["result"]["summary"]["raw_items"] == 2

    assert due_slots(now(), ["06:30", "18:30"], set()) == ["2026-12-04 06:30"]
    assert due_slots(now(), ["06:30"], {"2026-12-04 06:30"}) == []
