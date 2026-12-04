"""Google Trends: mức quan tâm theo thời gian, truy vấn tăng mạnh / hàng đầu, phân bố theo tỉnh — geo=VN.

Không cần IP Việt Nam. Dùng các endpoint mà chính trang trends.google.com gọi (explore → widgetdata),
giống thư viện pytrends. Google giới hạn tần suất khá chặt: collector nghỉ vài giây giữa các từ khoá,
gặp lỗi 429 thì chờ rồi thử lại, quá nhiều lần thì dừng sớm và ghi chú lại (lần sau chạy tiếp).

Khi được duyệt Google Trends API (alpha) chính thức, chỉ cần thay lớp TrendsClient.
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterable
from datetime import datetime, timezone
from typing import Any

import httpx

from radar.collectors.base import Collector
from radar.jsonwalk import get, parse_json_lenient
from radar.models import RawItem

ROOT = "https://trends.google.com"


class RateLimited(RuntimeError):
    pass


class TrendsClient:
    def __init__(self, http: httpx.Client, geo: str = "VN", hl: str = "vi", tz: int = -420, sleep: float = 4):
        self.http = http
        self.geo = geo
        self.hl = hl
        self.tz = tz
        self.sleep = sleep
        self._warmed = False

    def _get(self, path: str, params: dict) -> Any:
        if not self._warmed:
            try:
                self.http.get(f"{ROOT}/trends/?geo={self.geo}")  # lấy cookie NID
            except httpx.HTTPError:
                pass
            self._warmed = True
        for attempt in range(3):
            res = self.http.get(ROOT + path, params={"hl": self.hl, "tz": self.tz, **params})
            if res.status_code == 429:
                time.sleep(self.sleep * (4 + attempt * 4))
                continue
            res.raise_for_status()
            data = parse_json_lenient(res.text)
            if not data:
                raise ValueError(f"Không đọc được phản hồi của Google Trends ({path})")
            return data[0]
        raise RateLimited("Google Trends giới hạn tần suất (429)")

    def explore(self, keyword: str, timeframe: str) -> list[dict]:
        req = {"comparisonItem": [{"keyword": keyword, "geo": self.geo, "time": timeframe}], "category": 0, "property": ""}
        data = self._get("/trends/api/explore", {"req": json.dumps(req, ensure_ascii=False)})
        return data.get("widgets", [])

    def widget(self, path: str, widget: dict) -> dict:
        return self._get(f"/trends/api/widgetdata/{path}", {"req": json.dumps(widget["request"], ensure_ascii=False), "token": widget["token"]})


def parse_timeline(data: dict) -> list[dict]:
    points = []
    for row in get(data, "default.timelineData", []) or []:
        values = row.get("value") or [None]
        if values[0] is None:
            continue
        ts = int(row.get("time", 0))
        points.append({"date": datetime.fromtimestamp(ts, tz=timezone.utc).date().isoformat(), "value": float(values[0])})
    return points


def parse_related(data: dict) -> tuple[list[dict], list[dict]]:
    """→ (top, rising)"""
    lists = get(data, "default.rankedList", []) or []
    top = lists[0].get("rankedKeyword", []) if len(lists) > 0 else []
    rising = lists[1].get("rankedKeyword", []) if len(lists) > 1 else []
    return top, rising


def rising_value(row: dict) -> float:
    """Mức tăng: "Breakout" (tăng trên 5000%) được quy đổi thành 5000."""
    fv = str(row.get("formattedValue", ""))
    if "breakout" in fv.lower() or "đột phá" in fv.lower() or "tăng vọt" in fv.lower():
        return 5000.0
    return float(row.get("value") or 0)


def parse_regions(data: dict) -> list[dict]:
    out = []
    for row in get(data, "default.geoMapData", []) or []:
        values = row.get("value") or [0]
        if values and values[0]:
            out.append({"geo": row.get("geoCode"), "geo_name": row.get("geoName"), "value": float(values[0])})
    return out


class GoogleTrendsCollector(Collector):
    name = "google_trends"
    source = "google_trends"

    def collect(self) -> Iterable[RawItem]:
        geo = self.opts.get("geo", "VN")
        timeframe = self.opts.get("timeframe", "today 3-m")
        keywords = self.ctx.unique_values("keyword", int(self.opts.get("max_keywords", 60)))
        # Lần lượt xoay vòng: từ khoá chưa chạy gần đây được ưu tiên (tránh bị chặn giữa chừng thì lần nào cũng chỉ chạy đầu danh sách)
        last = self.ctx.store.get("google_trends:last_run", {})
        keywords.sort(key=lambda sv: last.get(sv.value, ""))
        client = TrendsClient(self.http(), geo=geo, sleep=float(self.opts.get("sleep_seconds", 4)))
        errors: list[str] = []
        done = 0

        for sv in keywords:
            if self.ctx.excluded(sv.value):
                continue
            try:
                widgets = {w.get("id"): w for w in client.explore(sv.value, timeframe)}
                time.sleep(client.sleep)
                base = {"industry_slug": sv.industry_slug, "company_id": sv.company_id}

                if "TIMESERIES" in widgets:
                    points = parse_timeline(client.widget("multiline", widgets["TIMESERIES"]))
                    if points:
                        values = [p["value"] for p in points]
                        yield self.item("interest", f"{geo}:{sv.value}", {
                            "keyword": sv.value, "geo": geo, "timeframe": timeframe, "points": points,
                            "average": round(sum(values) / len(values), 2), "latest": values[-1],
                        }, title=sv.value, metric=values[-1], **base)
                    time.sleep(client.sleep)

                if "RELATED_QUERIES" in widgets:
                    top, rising = parse_related(client.widget("relatedsearches", widgets["RELATED_QUERIES"]))
                    for row in rising:
                        q = row.get("query")
                        if q and not self.ctx.excluded(q):
                            yield self.item("rising_query", f"{geo}:{sv.value}:{q}", {
                                "seed": sv.value, "query": q, "value": rising_value(row), "formatted_value": row.get("formattedValue"), "geo": geo,
                            }, title=q, metric=rising_value(row), **base)
                    for row in top:
                        q = row.get("query")
                        if q and not self.ctx.excluded(q):
                            yield self.item("top_query", f"{geo}:{sv.value}:{q}", {
                                "seed": sv.value, "query": q, "value": row.get("value"), "geo": geo,
                            }, title=q, metric=float(row.get("value") or 0), **base)
                    time.sleep(client.sleep)

                if self.opts.get("regions", True) and "GEO_MAP" in widgets:
                    for r in parse_regions(client.widget("comparedgeo", widgets["GEO_MAP"])):
                        yield self.item("region", f"{sv.value}:{r['geo']}", {"keyword": sv.value, **r}, title=f"{sv.value} · {r['geo_name']}", metric=r["value"], **base)
                    time.sleep(client.sleep)

                last[sv.value] = self.ctx.now.isoformat()
                done += 1
            except RateLimited:
                errors.append(f"Bị giới hạn tần suất sau {done} từ khoá; lần chạy sau sẽ làm tiếp các từ khoá còn lại.")
                break
            except (httpx.HTTPError, ValueError, KeyError) as e:
                errors.append(f"{sv.value}: {e}")

        self.ctx.store.put("google_trends:last_run", last)
        self.ctx.notes["keywords_done"] = done
        self.ctx.notes["keywords_total"] = len(keywords)
        if errors:
            self.ctx.notes["errors"] = errors[:30]
