"""Đẩy DỮ LIỆU MẪU lên web để xem giao diện Radar khi chưa chạy collector thật (ví dụ trên máy local).

    python scripts/demo_data.py            # dùng .env hiện tại (RADAR_WEB_URL, RADAR_SECRET)

Không dùng trên web thật đang có khách: dữ liệu mẫu sẽ lẫn vào dữ liệu thật.
"""

from __future__ import annotations

import math
import random
import sys
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from radar.collectors.base import Collector  # noqa: E402
from radar.runner import Runner  # noqa: E402
from radar.settings import load_settings  # noqa: E402

HASHTAGS = {
    "fnb": [("banhkembap", 2.5), ("trasuamuoi", 1.2), ("anvatdanang", 0.4), ("banhkemhanquoc", -0.4), ("cafemuoi", 0.9)],
    "my-pham": [("kemchongnang", 0.8), ("skincareroutine", 0.1), ("serumvitc", 1.5), ("duongdamuadong", 2.0)],
    "thoi-trang": [("outfitnoel", 3.0), ("phoidomuadong", 1.0), ("aokhoacda", -0.2)],
}
SONGS = [("Nắng Ấm Xa Dần", "Sơn Tùng M-TP"), ("Giáng Sinh Vui Vẻ", "Remix"), ("Lofi Chill", "VN Beats")]
QUERIES = {"fnb": [("bánh kem", "bánh kem bắp", 400), ("bánh kem", "bánh kem noel", 5000), ("trà sữa", "trà sữa muối", 250)],
           "my-pham": [("kem chống nắng", "kem chống nắng cho da dầu", 180), ("serum", "serum vitamin c", 300)],
           "thoi-trang": [("áo khoác", "áo khoác dạ nữ", 220), ("phối đồ", "phối đồ noel", 5000)]}


def series(days: int, growth: float, base: float = 0.2) -> list[dict]:
    now = datetime.now()
    out = []
    for i in range(days):
        t = (now - timedelta(days=days - 1 - i))
        x = i / max(1, days - 1)
        v = base * (1 + growth * x ** 2) if growth >= 0 else base * (1 + abs(growth)) * (1 - abs(growth) * x * 0.8)
        out.append({"time": int(t.timestamp()), "value": round(max(0.01, v + random.uniform(-0.02, 0.02)), 3)})
    return out


class DemoCollector(Collector):
    name = "demo"
    source = "creative_center"

    def collect(self):
        random.seed(datetime.now().strftime("%Y%m%d"))
        names = {"fnb": "Food & Beverage", "my-pham": "Beauty & Personal Care", "thoi-trang": "Apparel & Accessories"}
        rank = 0
        for slug, tags in HASHTAGS.items():
            for tag, growth in tags:
                rank += 1
                for period in (7, 30):
                    self.source = "creative_center"
                    yield self.item("hashtag", f"VN:{period}:all:{tag}", {
                        "hashtag_id": tag, "hashtag_name": tag, "rank": rank, "publish_cnt": random.randint(200, 9000),
                        "video_views": random.randint(100_000, 9_000_000), "industry_info": {"id": 1, "value": names[slug]},
                        "trend": series(period, growth), "_period": period, "_country": "VN"}, title=f"#{tag}", metric=random.randint(100_000, 9_000_000), industry_slug=slug)
        for i, (title, author) in enumerate(SONGS, 1):
            self.source = "creative_center"
            yield self.item("song", f"VN:7:all:s{i}", {"clip_id": f"s{i}", "title": title, "author": author, "rank": i, "trend": series(7, 1.5 - i * 0.5), "_period": 7},
                            title=f"{title} – {author}", metric=float(i))
        for slug, qs in QUERIES.items():
            for seed, q, val in qs:
                self.source = "google_trends"
                yield self.item("rising_query", f"VN:{seed}:{q}", {"seed": seed, "query": q, "value": val, "formatted_value": "Breakout" if val >= 5000 else f"+{val}%", "geo": "VN"},
                                title=q, metric=float(val), industry_slug=slug)
                pts = [{"date": (datetime.now() - timedelta(days=89 - d)).date().isoformat(), "value": round(30 + 40 * math.sin(d / 14) + d / 3)} for d in range(0, 90, 7)]
                yield self.item("interest", f"VN:{seed}", {"keyword": seed, "geo": "VN", "points": pts, "average": 40, "latest": pts[-1]["value"]}, title=seed, metric=pts[-1]["value"], industry_slug=slug)
                self.source = "autocomplete"
                yield self.item("google", f"{seed}:{q}", {"seed": seed, "suggestion": q, "position": 1, "is_new": True}, title=q, metric=1.0, industry_slug=slug)
        for i in range(6):
            self.source = "ad_library"
            yield self.item("ad", f"demo-ad-{i}", {"ad_archive_id": f"demo-ad-{i}", "page_name": ["Tiệm bánh Mai", "Trà sữa Gấu", "Beauty Lab"][i % 3],
                                                   "text": "Ưu đãi Noel: giảm 20% cho đơn đầu tiên", "start_date": (datetime.now() - timedelta(days=5 + i * 9)).date().isoformat(),
                                                   "days_running": 5 + i * 9, "collation_count": i + 1, "platforms": ["FACEBOOK", "INSTAGRAM"], "query": "bánh kem"},
                            title="Ưu đãi Noel", metric=float(5 + i * 9), industry_slug="fnb")
        self.source = "news"
        yield self.item("article", "demo-news-1", {"feed_title": "Báo mẫu", "link": "https://example.vn/1", "published_at": datetime.now().isoformat(), "matched": ["bánh kem"]},
                        title="Bánh kem bắp lên ngôi mùa Noel", metric=1.0, industry_slug="fnb")
        self.source = "youtube"
        yield self.item("trending", "VN:demo1", {"title": "Video thịnh hành mẫu", "channel_title": "Kênh mẫu", "view_count": 1_200_000, "published_at": datetime.now().isoformat()},
                        title="Video thịnh hành mẫu", metric=1_200_000)


if __name__ == "__main__":
    settings = load_settings()
    settings.collectors = {"demo": {"enabled": True}}
    result = Runner(settings, registry={"demo": DemoCollector}).run(mode="all", trigger="manual", force=True)
    print(result["status"], result.get("summary"))
