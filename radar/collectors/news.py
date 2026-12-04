"""Báo chí qua RSS (nguồn rss ở 3 tầng): bài mới, kèm từ khoá ngành/công ty xuất hiện trong bài."""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from datetime import datetime, timedelta, timezone

import feedparser
import httpx

from radar.collectors.base import Collector
from radar.models import RawItem
from radar.textnorm import contains_term


class NewsCollector(Collector):
    name = "news"
    source = "news"

    def collect(self) -> Iterable[RawItem]:
        max_age = timedelta(days=int(self.opts.get("max_age_days", 3)))
        keywords = self.ctx.sources("keyword")
        errors: list[str] = []
        with self.http() as http:
            for feed in self.ctx.unique_values("rss"):
                try:
                    res = http.get(feed.value)
                    res.raise_for_status()
                    parsed = feedparser.parse(res.content)
                except httpx.HTTPError as e:
                    errors.append(f"{feed.value}: {e}")
                    continue
                feed_title = feed.label or parsed.feed.get("title") or feed.value
                for entry in parsed.entries:
                    published = None
                    if entry.get("published_parsed"):
                        published = datetime(*entry.published_parsed[:6], tzinfo=timezone.utc)
                        if self.ctx.now - published > max_age:
                            continue
                    title = entry.get("title", "")
                    summary = (entry.get("summary") or "")[:600]
                    if self.ctx.excluded(title):
                        continue
                    matched = [k for k in keywords if contains_term(f"{title} {summary}", k.value)]
                    industries = {k.industry_slug for k in matched if k.industry_slug}
                    link = entry.get("link", "")
                    yield self.item("article", hashlib.sha1(link.encode()).hexdigest(), {
                        "feed": feed.value, "feed_title": feed_title, "link": link, "summary": summary,
                        "published_at": published.isoformat() if published else None,
                        "matched": sorted({k.value for k in matched}),
                    }, title=title, metric=float(len(matched)) if matched else None,
                        industry_slug=next(iter(industries)) if len(industries) == 1 else feed.industry_slug, company_id=feed.company_id)
        if errors:
            self.ctx.notes["errors"] = errors[:30]
