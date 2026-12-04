"""Facebook Ad Library: quảng cáo đang chạy tại Việt Nam, theo từ khoá ngách và theo trang đối thủ.

Không cần IP Việt Nam, không cần đăng nhập. API chính thức của Meta KHÔNG trả quảng cáo thương mại
ngoài EU, nên phải đọc trang web Ad Library bằng Playwright và bắt JSON (GraphQL) mà trang tải về.

Meta không công bố chi tiêu hay lượt hiển thị của quảng cáo thương mại. Tín hiệu hữu ích nhất:
quảng cáo chạy càng lâu (days_running) và càng nhiều phiên bản (collation_count) thì nhiều khả năng đang hiệu quả.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote

from radar.collectors.base import Collector
from radar.jsonwalk import find_dicts, get, parse_json_lenient, unique_by
from radar.models import RawItem

LIBRARY = "https://www.facebook.com/ads/library/"


def search_url(country: str, query: str | None = None, page_id: str | None = None) -> str:
    base = f"{LIBRARY}?active_status=active&ad_type=all&country={country}&media_type=all"
    if page_id:
        return f"{base}&view_all_page_id={page_id}&search_type=page"
    return f"{base}&q={quote(query or '')}&search_type=keyword_unordered"


def page_id_from(value: str | None) -> str | None:
    """Lấy ID trang từ "123456", "facebook.com/profile.php?id=123456" hoặc link Ad Library có view_all_page_id."""
    if not value:
        return None
    value = value.strip()
    if value.isdigit():
        return value
    m = re.search(r"(?:view_all_page_id|id)=(\d{5,})", value)
    return m.group(1) if m else None


def _text(ad: dict) -> str | None:
    snap = ad.get("snapshot") or {}
    body = snap.get("body")
    if isinstance(body, dict):
        text = body.get("text") or get(body, "markup.__html")
    else:
        text = body
    if not text:
        cards = snap.get("cards") or []
        text = next((c.get("body") for c in cards if isinstance(c, dict) and c.get("body")), None)
    return re.sub(r"<[^>]+>", "", text) if isinstance(text, str) else None


def normalize_ad(ad: dict, now: datetime) -> dict:
    snap = ad.get("snapshot") or {}
    start = ad.get("start_date")
    start_dt = datetime.fromtimestamp(int(start), tz=timezone.utc) if isinstance(start, (int, float)) or (isinstance(start, str) and start.isdigit()) else None
    cards = [c for c in (snap.get("cards") or []) if isinstance(c, dict)]
    images = [i.get("original_image_url") or i.get("resized_image_url") for i in (snap.get("images") or []) if isinstance(i, dict)]
    images += [c.get("original_image_url") for c in cards if c.get("original_image_url")]
    videos = [v.get("video_preview_image_url") for v in (snap.get("videos") or []) if isinstance(v, dict)]
    return {
        "ad_archive_id": str(ad.get("ad_archive_id")),
        "page_id": str(ad.get("page_id") or snap.get("page_id") or ""),
        "page_name": ad.get("page_name") or snap.get("page_name"),
        "text": _text(ad),
        "title": snap.get("title") or next((c.get("title") for c in cards if c.get("title")), None),
        "cta_text": snap.get("cta_text"),
        "link_url": snap.get("link_url"),
        "display_format": snap.get("display_format"),
        "platforms": ad.get("publisher_platform") or [],
        "start_date": start_dt.date().isoformat() if start_dt else None,
        "days_running": (now.astimezone(timezone.utc) - start_dt).days if start_dt else None,
        "is_active": ad.get("is_active"),
        "collation_count": ad.get("collation_count"),
        "images": [i for i in images if i][:4],
        "video_previews": [v for v in videos if v][:2],
    }


def extract_ads(responses: list[Any]) -> list[dict]:
    ads = []
    for data in responses:
        ads.extend(find_dicts(data, lambda d: "ad_archive_id" in d and ("snapshot" in d or "page_name" in d)))
    return unique_by(ads, lambda d: str(d.get("ad_archive_id")))


class AdLibraryCollector(Collector):
    name = "ad_library"
    source = "ad_library"

    def targets(self) -> list[dict]:
        """Danh sách tìm kiếm: từ khoá ad_query (ngành/công ty/hệ thống) + trang đối thủ + nguồn ad_page."""
        out: list[dict] = []
        for sv in self.ctx.unique_values("ad_query"):
            out.append({"query": sv.value, "industry_slug": sv.industry_slug, "company_id": sv.company_id})
        for sv in self.ctx.sources("ad_page"):
            pid = page_id_from(sv.value)
            out.append({"page_id": pid, "query": None if pid else sv.value, "industry_slug": sv.industry_slug, "company_id": sv.company_id, "label": sv.label})
        for company in self.ctx.companies:
            for comp in company.get("competitors", []):
                if not comp.get("facebook_page"):
                    continue
                pid = page_id_from(comp["facebook_page"])
                out.append({
                    "page_id": pid, "query": None if pid else comp["name"], "competitor": comp["name"],
                    "company_id": company["id"], "industry_slug": self.ctx.industry_slug(company.get("industry_id")),
                })
        return out

    def collect(self) -> Iterable[RawItem]:
        from radar.browser import capture_json, open_page, scroll

        country = self.opts.get("country", "VN")
        limit = int(self.opts.get("max_ads_per_query", 60))
        errors: list[str] = []
        with open_page(proxy=self.proxy, headless=self.ctx.settings.headless) as page:
            for t in self.targets():
                label = t.get("competitor") or t.get("query") or t.get("page_id")
                captured = capture_json(page, lambda u: "/api/graphql" in u or "/ads/library/async" in u)
                try:
                    page.goto(search_url(country, t.get("query"), t.get("page_id")), wait_until="domcontentloaded", timeout=60000)
                    page.wait_for_timeout(4000)
                    scroll(page, int(self.opts.get("scrolls", 4)))
                    html = page.content()
                except Exception as e:  # noqa: BLE001
                    errors.append(f"{label}: {e.__class__.__name__}")
                    captured.stop()
                    continue
                captured.stop()
                responses = [d for c in captured for d in c.data]
                # Kết quả đầu tiên thường nằm sẵn trong HTML (thẻ <script type="application/json">)
                for blob in re.findall(r'<script type="application/json"[^>]*>(.*?)</script>', html, flags=re.S):
                    if "ad_archive_id" in blob:
                        responses.extend(parse_json_lenient(blob))
                ads = extract_ads(responses)[:limit]
                if not ads:
                    errors.append(f"{label}: không thấy quảng cáo (có thể không có, hoặc Facebook yêu cầu đăng nhập)")
                for ad in ads:
                    n = normalize_ad(ad, self.ctx.now)
                    n.update({"query": label, "competitor": t.get("competitor"), "search_type": "page" if t.get("page_id") else "keyword"})
                    yield self.item(
                        "ad", n["ad_archive_id"], n,
                        title=(n["page_name"] or "") + (": " + n["text"][:120] if n.get("text") else ""),
                        metric=n["days_running"], industry_slug=t.get("industry_slug"), company_id=t.get("company_id"),
                    )
        if errors:
            self.ctx.notes["errors"] = errors[:30]
