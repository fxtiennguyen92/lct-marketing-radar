"""YouTube Data API v3 (chính thức): video thịnh hành tại Việt Nam và video mới theo từ khoá ngách.

Cần YOUTUBE_API_KEY (Google Cloud → bật YouTube Data API v3 → tạo API key).
Hạn mức mặc định 10.000 đơn vị/ngày: video thịnh hành tốn 1 đơn vị, mỗi lần tìm theo từ khoá tốn 100,
nên số từ khoá mỗi lần chạy được giới hạn (max_keywords).
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import timedelta

import httpx

from radar.collectors.base import Collector
from radar.jsonwalk import to_number
from radar.models import RawItem

API = "https://www.googleapis.com/youtube/v3"


def video_payload(v: dict, **extra) -> dict:
    sn = v.get("snippet", {})
    st = v.get("statistics", {})
    return {
        "video_id": v.get("id") if isinstance(v.get("id"), str) else (v.get("id") or {}).get("videoId"),
        "title": sn.get("title"),
        "channel_title": sn.get("channelTitle"),
        "published_at": sn.get("publishedAt"),
        "tags": (sn.get("tags") or [])[:15],
        "category_id": sn.get("categoryId"),
        "view_count": to_number(st.get("viewCount")),
        "like_count": to_number(st.get("likeCount")),
        "comment_count": to_number(st.get("commentCount")),
        "url": f"https://www.youtube.com/watch?v={v.get('id') if isinstance(v.get('id'), str) else ''}",
        **extra,
    }


class YoutubeCollector(Collector):
    name = "youtube"
    source = "youtube"

    def check(self) -> str | None:
        return None if self.ctx.settings.youtube_api_key else "Chưa có YOUTUBE_API_KEY trong .env"

    def collect(self) -> Iterable[RawItem]:
        key = self.ctx.settings.youtube_api_key
        region = self.opts.get("region", "VN")
        lang = self.opts.get("language", "vi")
        errors: list[str] = []
        with self.http() as http:
            try:
                res = http.get(f"{API}/videos", params={"part": "snippet,statistics", "chart": "mostPopular", "regionCode": region, "maxResults": 50, "key": key})
                res.raise_for_status()
                for rank, v in enumerate(res.json().get("items", []), start=1):
                    p = video_payload(v, rank=rank, region=region)
                    yield self.item("trending", f"{region}:{v['id']}", p, title=p["title"], metric=p["view_count"])
            except httpx.HTTPError as e:
                errors.append(f"thịnh hành: {e}")

            after = (self.ctx.now - timedelta(days=int(self.opts.get("days", 7)))).astimezone().isoformat(timespec="seconds")
            for sv in self.ctx.unique_values("keyword", int(self.opts.get("max_keywords", 15))):
                try:
                    res = http.get(f"{API}/search", params={
                        "part": "snippet", "q": sv.value, "type": "video", "regionCode": region, "relevanceLanguage": lang,
                        "order": "viewCount", "publishedAfter": after, "maxResults": 15, "key": key,
                    })
                    res.raise_for_status()
                    ids = [i["id"]["videoId"] for i in res.json().get("items", []) if i.get("id", {}).get("videoId")]
                    if not ids:
                        continue
                    res = http.get(f"{API}/videos", params={"part": "snippet,statistics", "id": ",".join(ids), "key": key})
                    res.raise_for_status()
                    for v in res.json().get("items", []):
                        p = video_payload(v, keyword=sv.value, region=region)
                        yield self.item("keyword_video", f"{sv.value}:{v['id']}", p, title=p["title"], metric=p["view_count"],
                                        industry_slug=sv.industry_slug, company_id=sv.company_id)
                except httpx.HTTPStatusError as e:
                    errors.append(f"{sv.value}: {e.response.status_code} {e.response.text[:200]}")
                    if e.response.status_code == 403:  # hết hạn mức trong ngày
                        break
                except httpx.HTTPError as e:
                    errors.append(f"{sv.value}: {e}")
        if errors:
            self.ctx.notes["errors"] = errors[:30]
