"""Số liệu hashtag ngách trên tiktok.com (tổng lượt xem, số video) — CẦN IP VIỆT NAM, mặc định tắt.

Mỗi lần chạy chỉ lấy con số tổng của từng hashtag (không tải video), lưu theo ngày để tính tốc độ tăng.
Bật khi đã có proxy VN: collectors.tiktok_hashtag.enabled = true và proxies.vn trong config.yaml.
Có thể thử chạy từ nước ngoài (lượt xem hashtag là tổng toàn cầu, hashtag tiếng Việt gần như toàn người Việt xem)
bằng cách đặt proxy: null — nhưng TikTok có thể chặn hoặc trả dữ liệu khác.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable

from radar.collectors.base import Collector
from radar.jsonwalk import find_dicts, to_number
from radar.models import RawItem
from radar.textnorm import tag


def parse_stats(html_or_json: str | dict) -> dict | None:
    data = html_or_json
    if isinstance(html_or_json, str):
        m = re.search(r'<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__"[^>]*>(.*?)</script>', html_or_json, flags=re.S)
        if not m:
            return None
        data = json.loads(m.group(1))
    for d in find_dicts(data, lambda x: "viewCount" in x and "videoCount" in x):
        return {"view_count": to_number(d.get("viewCount")), "video_count": to_number(d.get("videoCount"))}
    return None


class TiktokHashtagCollector(Collector):
    name = "tiktok_hashtag"
    source = "tiktok"
    needs_vn_ip = True

    def check(self) -> str | None:
        if self.opts.get("proxy") is None:  # người dùng chủ động thử không proxy
            return None
        return super().check()

    def collect(self) -> Iterable[RawItem]:
        from radar.browser import capture_json, open_page

        errors: list[str] = []
        with open_page(proxy=self.proxy, headless=self.ctx.settings.headless) as page:
            for sv in self.ctx.unique_values("hashtag", int(self.opts.get("max_hashtags", 60))):
                name = tag(sv.value)
                captured = capture_json(page, lambda u: "/api/challenge/detail" in u)
                try:
                    page.goto(f"https://www.tiktok.com/tag/{name}", wait_until="domcontentloaded", timeout=45000)
                    page.wait_for_timeout(2500)
                    stats = parse_stats(page.content())
                    if not stats:
                        for c in captured:
                            for d in c.data:
                                stats = stats or parse_stats(d)
                except Exception as e:  # noqa: BLE001
                    errors.append(f"#{name}: {e.__class__.__name__}")
                    stats = None
                captured.stop()
                if not stats:
                    errors.append(f"#{name}: không đọc được số liệu")
                    continue
                yield self.item("hashtag_stats", name.lower(), {"tag": name, **stats, "points": []}, title=f"#{name}",
                                metric=stats["view_count"], industry_slug=sv.industry_slug, company_id=sv.company_id)
                page.wait_for_timeout(1500)
        if errors:
            self.ctx.notes["errors"] = errors[:30]
