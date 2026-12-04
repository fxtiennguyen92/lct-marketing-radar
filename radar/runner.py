"""Điều phối một lần chạy: thu thập → gửi dữ liệu thô → xử lý → chấm điểm → ý tưởng → kế hoạch → báo cáo.

Mỗi bước được ghi lại (trạng thái, số bản ghi, lỗi, ghi chú) và gửi lên web để admin xem ở Radar → Lần chạy.
Lỗi ở một bước không dừng cả lần chạy.
"""

from __future__ import annotations

import logging
import traceback
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from radar.ai.claude import AiError, ClaudeClient
from radar.collectors import REGISTRY, SOURCE_TO_COLLECTORS, CollectContext, Collector
from radar.models import Trend
from radar.pipeline import ideas as ideas_step
from radar.pipeline import plans as plans_step
from radar.pipeline.embeddings import Embedder, cluster_topics
from radar.pipeline.normalize import build_trends
from radar.pipeline.scoring import run_scoring
from radar.settings import Settings
from radar.store import Store
from radar.textnorm import contains_term
from radar.web import WebClient, WebError

log = logging.getLogger("radar.run")

# Điểm bị luật loại vì khác ngành không gửi lên web (quá nhiều, không có ích khi xem)
QUIET_RULES = {"Khác ngành", "Công ty chưa chọn ngành, trend thuộc ngành cụ thể"}


class Runner:
    def __init__(self, settings: Settings, store: Store | None = None, web: WebClient | None = None,
                 registry: dict[str, type[Collector]] | None = None, ai_factory: Callable[[str, Callable], ClaudeClient] | None = None):
        self.settings = settings
        self.store = store or Store(settings.db_path)
        self.web = web or WebClient(settings.web_url, settings.secret, self.store, dry_run=settings.dry_run, dry_dir=settings.data_dir / "dry-run")
        self.registry = registry or REGISTRY
        self.ai_factory = ai_factory or (lambda run_uuid, on_call: ClaudeClient(settings, self.store, run_uuid, on_call))
        self.tz = ZoneInfo(settings.timezone)

    # ------------------------------------------------------------------
    def run(self, mode: str = "all", collector: str | None = None, force: bool = False, trigger: str = "manual") -> dict[str, Any]:
        run_uuid = str(uuid.uuid4())
        now = datetime.now(self.tz)
        self.steps: list[dict] = []
        self.ai_calls: list[dict] = []
        summary: dict[str, Any] = {"mode": mode, "collector": collector, "force": force}
        log.info("Bắt đầu lần chạy %s (chế độ %s)", run_uuid, mode)
        self.web.report_run({"uuid": run_uuid, "trigger": trigger, "host": self.settings.host, "status": "running", "started_at": now.isoformat()})

        try:
            config = self.web.get_config()
        except WebError as e:
            log.error("Không lấy được cấu hình từ web: %s", e)
            self.web.report_run({"uuid": run_uuid, "status": "failed", "finished_at": datetime.now(self.tz).isoformat(), "error": str(e)})
            return {"status": "failed", "error": str(e)}

        if mode in ("all", "collect"):
            summary["raw_items"] = self._collect(config, now, run_uuid, collector)
            self._flush("collect:flush")

        trends: list[Trend] = []
        scores: list = []
        ai = self.ai_factory(run_uuid, self.ai_calls.append)
        if mode in ("all", "pipeline", "plans"):
            trends = self._step("pipeline:trends", lambda: self._trends(config, now, run_uuid)) or []
            summary["trends"] = len(trends)
        if mode in ("all", "pipeline"):
            scores = self._step("pipeline:score", lambda: self._score(config, trends, ai, run_uuid)) or []
            summary["scores"] = len(scores)
            if ai.configured:
                summary["ideas"] = self._step("pipeline:ideas", lambda: self._ideas(config, scores, ai, now, run_uuid)) or 0
            else:
                self._skip("pipeline:ideas", "Chưa có ANTHROPIC_API_KEY: bỏ qua bước AI")
        if mode in ("all", "plans"):
            if ai.configured:
                summary["plans"] = self._step("pipeline:plans", lambda: self._plans(config, trends, ai, now, run_uuid, force or mode == "plans")) or 0
            else:
                self._skip("pipeline:plans", "Chưa có ANTHROPIC_API_KEY: bỏ qua bước AI")

        if self.ai_calls:
            self.web.send_batches("/ai-calls", "calls", self.ai_calls, {"run_uuid": run_uuid})
            summary["ai_calls"] = len(self.ai_calls)
            summary["ai_cost_usd"] = round(sum(c.get("cost_usd") or 0 for c in self.ai_calls), 4)
        self._flush("finish:flush")

        errors = [s for s in self.steps if s["status"] == "error"]
        ok = [s for s in self.steps if s["status"] == "ok"]
        status = "success" if not errors else ("partial" if ok else "failed")
        finished = datetime.now(self.tz)
        summary["duration_seconds"] = int((finished - now).total_seconds())
        self.web.report_run({
            "uuid": run_uuid, "status": status, "finished_at": finished.isoformat(), "summary": summary, "steps": self.steps,
            "error": "\n".join(f"{s['step']}: {s['error']}" for s in errors)[:5000] or None,
        })
        self.web.flush()
        log.info("Xong lần chạy %s: %s %s", run_uuid, status, summary)
        return {"status": status, "run_uuid": run_uuid, "summary": summary, "steps": self.steps}

    # ------------------------------------------------------------------
    def _step(self, name: str, fn: Callable[[], Any]) -> Any:
        started = datetime.now(self.tz)
        step = {"step": name, "status": "ok", "records": 0, "started_at": started.isoformat()}
        try:
            result = fn()
            step["records"] = result if isinstance(result, int) else (len(result) if hasattr(result, "__len__") else 0)
            return result
        except AiError as e:
            step["status"] = "error"
            step["error"] = str(e)
        except Exception as e:  # noqa: BLE001
            log.exception("Bước %s lỗi", name)
            step["status"] = "error"
            step["error"] = f"{e.__class__.__name__}: {e}\n" + "".join(traceback.format_exc().splitlines(keepends=True)[-6:])
        finally:
            step["finished_at"] = datetime.now(self.tz).isoformat()
            self.steps.append(step)
        return None

    def _skip(self, name: str, reason: str) -> None:
        now = datetime.now(self.tz).isoformat()
        self.steps.append({"step": name, "status": "skipped", "records": 0, "started_at": now, "finished_at": now, "error": reason})

    def _flush(self, name: str) -> None:
        sent, failed = self.web.flush()
        if failed:
            self._skip(name, "Gửi lên web chưa xong, phần còn lại sẽ gửi ở lần chạy sau.")
            self.steps[-1]["status"] = "error"

    # ------------------------------------------------------------------
    def collector_names(self, which: str | None) -> list[str]:
        if which:
            names = SOURCE_TO_COLLECTORS.get(which, [which])
            return [n for n in names if n in self.registry]
        return [n for n in self.registry if self.settings.collector(n).get("enabled")]

    def _collect(self, config: dict, now: datetime, run_uuid: str, which: str | None) -> int:
        total = 0
        for name in self.collector_names(which):
            ctx = CollectContext(self.settings, config, self.store, now=now)
            collector = self.registry[name](ctx)
            reason = collector.check()
            if reason:
                self._skip(f"collect:{name}", reason)
                continue

            def go(c=collector, ctx=ctx) -> int:
                items = list(c.collect())
                self.store.save_raw(items, run_uuid)
                self.web.send_batches("/raw-items", "items", [i.to_api() for i in items], {"run_uuid": run_uuid})
                return len(items)

            n = self._step(f"collect:{name}", go)
            if ctx.notes:
                self.steps[-1]["meta"] = ctx.notes
            total += n or 0
        return total

    def _industry_maps(self, config: dict) -> tuple[dict[int, dict], dict[str, str]]:
        industries = {i["id"]: i for i in config.get("industries", [])}
        return industries, {i["slug"]: i["name"] for i in industries.values()}

    def _trends(self, config: dict, now: datetime, run_uuid: str) -> list[Trend]:
        _, names = self._industry_maps(config)
        since = (now - timedelta(days=self.settings.trend_window_days)).date().isoformat()
        system_excludes = [s["value"] for s in config.get("sources", []) if s["type"] == "exclude" and s["scope"] == "system"]
        first_seen = self.store.get("trend_first_seen", {})
        trends = build_trends(
            self.store.raw_since(since), now.date(), names, first_seen=first_seen,
            hidden=set(config.get("hidden_trend_keys") or []),
            excluded=lambda label: any(contains_term(label, x) for x in system_excludes),
        )
        for t in trends:
            if t.first_seen_at and t.key not in first_seen:
                first_seen[t.key] = t.first_seen_at.isoformat()
        self.store.put("trend_first_seen", first_seen)

        # Gom chủ đề trong từng ngành
        if trends:
            embedder = Embedder(self.settings, self.store)
            threshold = 0.82 if embedder.semantic else 0.6
            groups: dict[str, list[Trend]] = {}
            for t in trends:
                groups.setdefault(t.industry_slug or "", []).append(t)
            for group in groups.values():
                vectors = embedder.embed([t.topic_text() for t in group])
                weights = [(t.velocity or 0) + (1 if t.stage in ("emerging", "rising") else 0) for t in group]
                for t, topic in zip(group, cluster_topics([t.label for t in group], vectors, weights, threshold)):
                    t.topic = topic

        self.web.send_batches("/trends", "trends", [t.to_api() for t in trends], {"run_uuid": run_uuid})
        self.web.flush()  # trend phải có trên web trước khi gửi điểm
        return trends

    def _sources_for(self, config: dict, company: dict, types: tuple[str, ...]) -> list[str]:
        out = []
        for s in config.get("sources", []):
            if s["type"] not in types:
                continue
            if s["scope"] == "company" and s["company_id"] != company["id"]:
                continue
            if s["scope"] == "industry" and s["industry_id"] != company.get("industry_id"):
                continue
            out.append(s["value"])
        return out

    def _score(self, config: dict, trends: list[Trend], ai: ClaudeClient, run_uuid: str) -> list:
        industries, _ = self._industry_maps(config)
        companies = config.get("companies", [])
        if not companies or not trends:
            return []
        embedder = Embedder(self.settings, self.store)
        scores = run_scoring(
            companies, industries, trends, embedder, ai if ai.configured else None,
            model=self.settings.model_fast, top_n=self.settings.ai_trends_per_company,
            keywords_for=lambda c: self._sources_for(config, c, ("keyword", "hashtag")),
            excludes_for=lambda c: self._sources_for(config, c, ("exclude",)),
            pinned=set(config.get("pinned_trend_keys") or []),
        )
        payload = [s.to_api() for s in scores if s.rule_pass or s.rule_note not in QUIET_RULES]
        self.web.send_batches("/scores", "scores", payload, {"run_uuid": run_uuid})
        return scores

    def _ideas(self, config: dict, scores: list, ai: ClaudeClient, now: datetime, run_uuid: str) -> int:
        industries, _ = self._industry_maps(config)
        ideas = ideas_step.run_ideas(
            ai, config.get("companies", []), industries, scores, self.store, now.date(),
            model=self.settings.model_writer, limit=self.settings.ideas_trends_per_company,
            per_trend=self.settings.ideas_per_trend, min_score=self.settings.idea_min_score,
        )
        self.web.send_batches("/ideas", "ideas", ideas, {"run_uuid": run_uuid})
        return len(ideas)

    def _plans(self, config: dict, trends: list[Trend], ai: ClaudeClient, now: datetime, run_uuid: str, force: bool) -> int:
        industries, _ = self._industry_maps(config)
        plans = plans_step.run_plans(
            ai, config.get("companies", []), industries, trends, self.store, now.date(),
            model=self.settings.model_planner, plan_day=self.settings.plan_day, force=force,
        )
        # Kế hoạch gửi trước để ý tưởng (nếu có) gắn được vào kế hoạch
        self.web.send_batches("/plans", "plans", plans, {"run_uuid": run_uuid})
        return len(plans)
