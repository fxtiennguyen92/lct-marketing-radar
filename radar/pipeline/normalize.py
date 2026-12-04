"""Gom dữ liệu thô thành trend.

Mỗi trend có khoá chuẩn hoá (bỏ dấu, chữ thường) để gộp biến thể từ nhiều nguồn:
  #DưỡngDa (Creative Center) + #duongda (số liệu hashtag TikTok) → tt_hashtag:duongda
  "kem chống nắng cho da dầu" (Google rising) + (gợi ý tìm kiếm mới) → q:kemchongnangchodadau
Dữ liệu chỉ để tham khảo (quảng cáo, báo chí, creator, video, Top Ads) không thành trend
nhưng vẫn nằm trong dữ liệu thô để admin xem.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from datetime import date, datetime

from radar.jsonwalk import to_number
from radar.models import RawItem, Trend
from radar.pipeline import velocity
from radar.textnorm import norm_key, tag


def _series(raw: list | None) -> dict[str, float]:
    out: dict[str, float] = {}
    for p in raw or []:
        if isinstance(p, dict):
            t = p.get("date") or p.get("time")
            v = to_number(p.get("value"))
        elif isinstance(p, (list, tuple)) and len(p) >= 2:
            t, v = p[0], to_number(p[1])
        else:
            continue
        if t is None or v is None:
            continue
        if isinstance(t, (int, float)) or (isinstance(t, str) and t.isdigit()):
            ts = float(t)
            d = datetime.fromtimestamp(ts / 1000 if ts > 1e11 else ts).date().isoformat()
        else:
            d = str(t)[:10]
        out[d] = v
    return out


class TrendBuilder:
    def __init__(self, industry_names: dict[str, str] | None = None):
        self.trends: dict[str, Trend] = {}
        self.industry_names = industry_names or {}

    def _get(self, key: str, label: str, kind: str, item: RawItem) -> Trend:
        t = self.trends.get(key)
        if t is None:
            t = self.trends[key] = Trend(key=key, label=label, kind=kind, industry_slug=item.industry_slug, first_seen_at=item.collected_at)
            if item.industry_slug:
                t.meta["industry_name"] = self.industry_names.get(item.industry_slug)
        t.industry_slug = t.industry_slug or item.industry_slug
        t.add_source(item.source)
        t.first_seen_at = min(t.first_seen_at or item.collected_at, item.collected_at)
        t.last_seen_at = max(t.last_seen_at or item.collected_at, item.collected_at)
        ref = item.ref()
        if ref not in t.raw_refs:
            t.raw_refs.append(ref)
        return t

    def add(self, item: RawItem) -> None:
        p = item.payload
        if item.source == "creative_center" and item.kind == "hashtag":
            name = tag(str(p.get("hashtag_name", "")))
            if not name:
                return
            t = self._get(f"tt_hashtag:{norm_key(name)}", f"#{name}", "hashtag", item)
            # Ưu tiên chuỗi của kỳ dài (30 ngày) nếu có
            if p.get("_period", 7) >= t.meta.get("series_period", 0):
                series = _series(p.get("trend"))
                if series:
                    t.points.update(series)
                    t.meta["series_period"] = p.get("_period", 7)
            t.latest_value = item.metric or t.latest_value
            t.meta.update({k: p[k] for k in ("rank", "publish_cnt", "video_views", "rank_diff") if k in p})
            if p.get("audience_ages"):
                t.meta["audience"] = p["audience_ages"]
        elif item.source == "creative_center" and item.kind == "song":
            ident = p.get("clip_id") or norm_key(item.title or "")
            t = self._get(f"tt_song:{ident}", f"♪ {item.title}", "song", item)
            series = _series(p.get("trend"))
            if series:
                t.points.update(series)
            t.meta.update({k: p[k] for k in ("rank", "author", "link", "duration") if k in p})
        elif item.source == "google_trends" and item.kind == "interest":
            kw = str(p.get("keyword", ""))
            t = self._get(f"gt:{norm_key(kw)}", kw, "query", item)
            t.points.update(_series(p.get("points")))
            t.latest_value = to_number(p.get("latest"))
            t.meta["seed"] = kw
        elif item.source == "google_trends" and item.kind == "rising_query":
            q = str(p.get("query", ""))
            t = self._get(f"q:{norm_key(q)}", q, "query", item)
            t.meta["seed"] = p.get("seed")
            t.meta["rise_percent"] = max(float(p.get("value") or 0), float(t.meta.get("rise_percent") or 0))
            t.meta.setdefault("signals", [])
            if "google_rising" not in t.meta["signals"]:
                t.meta["signals"].append("google_rising")
        elif item.source == "autocomplete" and p.get("is_new"):
            s = str(p.get("suggestion", ""))
            t = self._get(f"q:{norm_key(s)}", s, "query", item)
            t.meta["seed"] = t.meta.get("seed") or p.get("seed")
            t.meta.setdefault("signals", [])
            sig = f"new_suggestion:{item.kind}"
            if sig not in t.meta["signals"]:
                t.meta["signals"].append(sig)
        elif item.source == "tiktok" and item.kind == "hashtag_stats":
            name = tag(str(p.get("tag", "")))
            t = self._get(f"tt_hashtag:{norm_key(name)}", f"#{name}", "hashtag", item)
            if item.metric is not None:
                t.meta.setdefault("views_by_day", {})[item.collected_date] = item.metric
                t.latest_value = item.metric
        elif item.source == "youtube" and item.kind == "keyword_video":
            kw = str(p.get("keyword", ""))
            t = self._get(f"yt:{norm_key(kw)}", f"YouTube: {kw}", "topic", item)
            t.meta["seed"] = kw
            day = item.collected_date
            t.meta.setdefault("views_by_day", {})
            t.meta["views_by_day"][day] = t.meta["views_by_day"].get(day, 0) + (item.metric or 0)

    def finish(self, today: date, hidden: set[str] | None = None, excluded=None) -> list[Trend]:
        out = []
        for t in self.trends.values():
            if hidden and t.key in hidden:
                continue
            if excluded and excluded(t.label):
                continue
            # Số liệu tuyệt đối theo ngày (lượt xem hashtag, tổng view YouTube) → chuỗi điểm
            by_day = t.meta.pop("views_by_day", None)
            if by_day and not t.points:
                t.points = dict(sorted(by_day.items()))
            if t.kind == "query" and not t.points and t.meta.get("rise_percent") is not None:
                t.velocity, t.stage, t.post_before = velocity.from_rise_percent(t.meta["rise_percent"], t.first_seen_at, today)
            elif t.kind == "query" and not t.points:
                # Chỉ có tín hiệu gợi ý tìm kiếm mới
                t.velocity, t.stage, t.post_before = None, "emerging", velocity._post_before("emerging", today)
            else:
                t.velocity, t.stage, t.post_before = velocity.compute(t.points, t.first_seen_at, today)
            if t.latest_value is None and t.points:
                t.latest_value = list(dict(sorted(t.points.items())).values())[-1]
            out.append(t)
        return out


def build_trends(items: Iterable[RawItem], today: date, industry_names: dict[str, str] | None = None,
                 first_seen: dict[str, str] | None = None, hidden: set[str] | None = None, excluded=None) -> list[Trend]:
    builder = TrendBuilder(industry_names)
    for item in items:
        builder.add(item)
    # Lần đầu thấy trend được nhớ qua các lần chạy (cửa sổ dữ liệu thô chỉ 30 ngày)
    for key, iso in (first_seen or {}).items():
        t = builder.trends.get(key)
        if t is not None:
            known = datetime.fromisoformat(iso)
            if t.first_seen_at is None or _comparable(known) < _comparable(t.first_seen_at):
                t.first_seen_at = known
    return builder.finish(today, hidden, excluded)


def _comparable(d: datetime) -> datetime:
    return d.replace(tzinfo=None) if d.tzinfo is None else d.astimezone().replace(tzinfo=None)


def group_by_key(trends: Iterable[Trend]) -> dict[str, list[Trend]]:
    out: dict[str, list[Trend]] = defaultdict(list)
    for t in trends:
        out[t.industry_slug or ""].append(t)
    return out
