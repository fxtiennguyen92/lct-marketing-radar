"""TikTok Creative Center: hashtag, bài nhạc, creator, video, Top Ads, Keyword Insights theo quốc gia và ngành.

Không cần IP Việt Nam (chọn quốc gia VN qua tham số) và không cần đăng nhập.

Cách lấy: mở từng trang Creative Center bằng Playwright, bắt các response JSON của API nội bộ
(đường dẫn chứa "creative_radar_api"), rồi gọi lại chính request đó với tham số khác (quốc gia, kỳ, trang, ngành).
Nếu TikTok đổi đường dẫn API, chạy `radar discover creative-center` để xem các URL mới và gửi log cho dev.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from radar.collectors.base import Collector
from radar.jsonwalk import find_dicts, get, to_number, unique_by
from radar.models import RawItem
from radar.textnorm import norm_key

BASE = "https://ads.tiktok.com/business/creativecenter"

PAGES = {
    "hashtag": f"{BASE}/inspiration/popular/hashtag/pc/en",
    "song": f"{BASE}/inspiration/popular/music/pc/en",
    "creator": f"{BASE}/inspiration/popular/creator/pc/en",
    "video": f"{BASE}/inspiration/popular/pc/en",
    "top_ad": f"{BASE}/inspiration/topads/pc/en",
    "keyword": f"{BASE}/keyword-insights/pc/en",
}

# Nhận diện một phần tử theo các khoá đặc trưng (không phụ thuộc vị trí trong JSON)
MATCHERS = {
    "hashtag": lambda d: "hashtag_name" in d,
    "song": lambda d: "clip_id" in d and ("title" in d or "song_name" in d),
    "creator": lambda d: "nick_name" in d and ("follower_cnt" in d or "tt_link" in d),
    "video": lambda d: ("item_id" in d or "id" in d) and "item_url" in d,
    "top_ad": lambda d: "ad_title" in d or ("brand_name" in d and "ctr" in d),
    "keyword": lambda d: "keyword" in d and any(k in d for k in ("ctr", "cvr", "post", "cost", "impression", "cpa")),
}

IDS = {
    "hashtag": lambda d: d.get("hashtag_id") or d.get("hashtag_name"),
    "song": lambda d: d.get("clip_id") or d.get("song_id"),
    "creator": lambda d: d.get("tcm_id") or d.get("user_id") or d.get("nick_name"),
    "video": lambda d: d.get("item_id") or d.get("id"),
    "top_ad": lambda d: d.get("id") or d.get("material_id") or d.get("ad_title"),
    "keyword": lambda d: d.get("keyword"),
}

TITLES = {
    "hashtag": lambda d: "#" + str(d.get("hashtag_name", "")).lstrip("#"),
    "song": lambda d: " – ".join(x for x in (d.get("title") or d.get("song_name"), d.get("author")) if x),
    "creator": lambda d: d.get("nick_name"),
    "video": lambda d: d.get("title") or d.get("item_url"),
    "top_ad": lambda d: d.get("ad_title") or d.get("brand_name"),
    "keyword": lambda d: d.get("keyword"),
}

METRICS = {
    "hashtag": lambda d: to_number(d.get("video_views")) or to_number(d.get("publish_cnt")),
    "song": lambda d: to_number(d.get("rank")),
    "creator": lambda d: to_number(d.get("follower_cnt")),
    "video": lambda d: to_number(d.get("vv") or d.get("play_count")),
    "top_ad": lambda d: to_number(d.get("like")),
    "keyword": lambda d: to_number(d.get("post") or d.get("impression")),
}


def parse_items(kind: str, responses: list[Any]) -> list[dict]:
    """Nhặt mọi phần tử của một loại trong các response (đã giải mã JSON)."""
    found: list[dict] = []
    for data in responses:
        found.extend(find_dicts(data, MATCHERS[kind]))
    return unique_by(found, lambda d: str(IDS[kind](d)))


def industry_options(responses: list[Any]) -> dict[str, str]:
    """Danh sách ngành mà trang trả về (để đổi tên ngành → id). {norm(tên): id}"""
    out: dict[str, str] = {}
    for data in responses:
        for d in find_dicts(data, lambda x: "id" in x and ("value" in x or "label" in x) and str(x.get("id", "")).isdigit()):
            name = d.get("value") or d.get("label")
            if isinstance(name, str) and len(str(d["id"])) >= 6:
                out[norm_key(name)] = str(d["id"])
    return out


def with_params(url: str, **params: Any) -> str:
    u = urlparse(url)
    q = dict(parse_qsl(u.query, keep_blank_values=True))
    for k, v in params.items():
        if v is None:
            q.pop(k, None)
        else:
            q[k] = str(v)
    return urlunparse(u._replace(query=urlencode(q)))


class CreativeCenterCollector(Collector):
    name = "creative_center"
    source = "creative_center"

    def collect(self) -> Iterable[RawItem]:
        from radar.browser import capture_json, open_page

        country = self.opts.get("country", "VN")
        periods = self.opts.get("periods", [7, 30])
        max_pages = int(self.opts.get("max_pages", 3))
        kinds = [k for k in self.opts.get("kinds", list(PAGES)) if k in PAGES]
        pages = {**PAGES, **(self.opts.get("pages") or {})}
        cc_industries = self.ctx.sources("cc_industry")
        seen_urls: set[str] = set()
        api_urls: list[str] = []
        errors: list[str] = []

        with open_page(proxy=self.proxy, headless=self.ctx.settings.headless) as page:
            for kind in kinds:
                captured = capture_json(page, lambda u: "creative_radar_api" in u)
                try:
                    page.goto(with_params(pages[kind], countryCode=country, period=periods[0]), wait_until="domcontentloaded", timeout=60000)
                    page.wait_for_timeout(int(self.opts.get("wait_ms", 7000)))
                except Exception as e:  # noqa: BLE001
                    captured.stop()
                    errors.append(f"{kind}: không mở được trang ({e.__class__.__name__})")
                    continue
                captured.stop()

                for c in captured:
                    if c.url not in seen_urls:
                        seen_urls.add(c.url)
                        api_urls.append(c.url.split("?")[0])

                list_calls = [c for c in captured if parse_items(kind, c.data)]
                options = industry_options([d for c in captured for d in c.data])
                filters = [(None, None)]
                for sv in cc_industries:
                    cc_id = sv.value if sv.value.isdigit() else options.get(norm_key(sv.value))
                    if cc_id:
                        filters.append((cc_id, sv.industry_slug))

                if not list_calls:
                    errors.append(f"{kind}: không bắt được API danh sách (TikTok có thể đã đổi trang)")
                    continue

                template = list_calls[0]
                # Dữ liệu ngay khi mở trang
                yield from self._items(kind, [d for c in list_calls for d in c.data], country, periods[0], None, None)

                for period in periods:
                    for cc_id, slug in filters:
                        for page_no in range(1, max_pages + 1):
                            url = with_params(template.url, country_code=country, period=period, page=page_no, industry_id=cc_id)
                            data = self._replay(page, url, template.request_headers)
                            if data is None:
                                errors.append(f"{kind}: gọi lại API bị từ chối (kỳ {period}, ngành {cc_id or 'tất cả'})")
                                break
                            items = parse_items(kind, [data])
                            if not items:
                                break
                            yield from self._items(kind, [data], country, period, cc_id, slug)

        self.ctx.notes["api_urls"] = sorted(set(api_urls))
        if errors:
            self.ctx.notes["errors"] = errors[:30]

    def _replay(self, page: Any, url: str, headers: dict[str, str]) -> Any | None:
        skip = {"host", "content-length", "cookie", "accept-encoding", "connection"}
        h = {k: v for k, v in headers.items() if not k.startswith(":") and k.lower() not in skip}
        try:
            res = page.request.get(url, headers=h, timeout=30000)
            data = res.json()
        except Exception:  # noqa: BLE001
            return None
        if isinstance(data, dict) and data.get("code") not in (0, None):
            return None
        return data

    def _items(self, kind: str, responses: list[Any], country: str, period: int, cc_id: str | None, slug: str | None) -> Iterable[RawItem]:
        for d in parse_items(kind, responses):
            ident = IDS[kind](d)
            industry = self.ctx.industry_by_cc_name(get(d, "industry_info.value")) or slug
            payload = {**d, "_period": period, "_country": country, "_industry_filter": cc_id}
            yield self.item(
                kind,
                f"{country}:{period}:{cc_id or 'all'}:{ident}",
                payload,
                title=TITLES[kind](d),
                metric=METRICS[kind](d),
                industry_slug=industry,
            )
