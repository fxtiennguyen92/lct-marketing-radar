import json
from datetime import datetime, timezone

import httpx
import pytest

from radar.collectors.ad_library import AdLibraryCollector, extract_ads, normalize_ad, page_id_from, search_url
from radar.collectors.autocomplete import AutocompleteCollector, parse_suggestions
from radar.collectors.base import CollectContext, Collector
from radar.collectors.creative_center import industry_options, parse_items, with_params
from radar.collectors.google_trends import GoogleTrendsCollector, parse_related, parse_regions, parse_timeline, rising_value
from radar.collectors.news import NewsCollector
from radar.collectors.tiktok_hashtag import parse_stats
from radar.collectors.youtube import YoutubeCollector
from tests.conftest import now, web_config


def ctx(settings, store, **cfg):
    return CollectContext(settings, web_config(**cfg), store, now=now())


def mock_http(monkeypatch, handler):
    def factory(self, **kwargs):
        return httpx.Client(transport=httpx.MockTransport(handler), headers=kwargs.get("headers"))
    monkeypatch.setattr(Collector, "http", factory)


def test_context_merges_three_tiers(settings, store):
    c = ctx(settings, store)
    kws = c.sources("keyword")
    assert {(k.value, k.industry_slug, k.company_id) for k in kws} == {("bánh kem", "fnb", None), ("bánh kem bắp", "fnb", 10), ("kem chống nắng", "my-pham", None)}
    assert c.industry_by_cc_name("food & beverage") == "fnb"
    assert c.excluded("Cờ bạc online")


def test_creative_center_parsing():
    resp = {"code": 0, "data": {"list": [
        {"hashtag_id": "1", "hashtag_name": "banhkem", "publish_cnt": 120, "video_views": 50000, "rank": 1, "industry_info": {"id": 22, "value": "Food & Beverage"},
         "trend": [{"time": 1764460800, "value": 0.2}, {"time": 1764547200, "value": 0.9}]},
        {"hashtag_id": "2", "hashtag_name": "skincare", "publish_cnt": 99, "video_views": 1000},
    ]}}
    items = parse_items("hashtag", [resp, resp])
    assert [i["hashtag_name"] for i in items] == ["banhkem", "skincare"]
    assert parse_items("song", [{"data": {"sound_list": [{"clip_id": "c1", "title": "Bài A", "author": "X"}]}}])[0]["clip_id"] == "c1"
    assert parse_items("keyword", [{"data": {"keyword_list": [{"keyword": "bánh kem", "ctr": 1.2, "post": 300}]}}])[0]["keyword"] == "bánh kem"
    opts = industry_options([{"data": {"industry": [{"id": "22000000000", "value": "Food & Beverage"}]}}])
    assert opts == {"foodbeverage": "22000000000"}
    url = with_params("https://ads.tiktok.com/creative_radar_api/v1/popular_trend/hashtag/list?page=1&limit=20&period=7&country_code=US", country_code="VN", period=30, page=2, industry_id=None)
    assert "country_code=VN" in url and "period=30" in url and "page=2" in url and "industry_id" not in url


def test_ad_library_parsing():
    graphql = {"data": {"ad_library_main": {"search_results_connection": {"edges": [{"node": {"collated_results": [
        {"ad_archive_id": "987", "page_id": "123", "page_name": "Tiệm Mai", "start_date": int(datetime(2026, 11, 4, tzinfo=timezone.utc).timestamp()),
         "publisher_platform": ["FACEBOOK", "INSTAGRAM"], "collation_count": 3, "is_active": True,
         "snapshot": {"body": {"text": "Bánh kem bắp giảm 20%"}, "title": "Ưu đãi", "cta_text": "Đặt ngay", "images": [{"original_image_url": "https://img/1.jpg"}]}},
    ]}}]}}}}
    ads = extract_ads([graphql, graphql])
    assert len(ads) == 1
    n = normalize_ad(ads[0], now())
    assert n["page_name"] == "Tiệm Mai" and n["text"].startswith("Bánh kem") and n["days_running"] == 30 and n["collation_count"] == 3
    assert page_id_from("https://www.facebook.com/profile.php?id=100064") == "100064"
    assert page_id_from("tiem-mai") is None
    assert "view_all_page_id=55" in search_url("VN", page_id="55")
    assert "q=b%C3%A1nh%20kem" in search_url("VN", "bánh kem")


def test_ad_library_targets(settings, store):
    c = AdLibraryCollector(ctx(settings, store, sources=web_config()["sources"] + [
        {"id": 9, "scope": "industry", "company_id": None, "industry_id": 1, "type": "ad_query", "value": "trà sữa", "label": None}]))
    targets = c.targets()
    assert {"query": "trà sữa", "industry_slug": "fnb", "company_id": None} in targets
    assert any(t.get("page_id") == "123456789" and t["company_id"] == 10 for t in targets)


def test_google_trends_parsers():
    assert parse_timeline({"default": {"timelineData": [{"time": "1764460800", "value": [40]}, {"time": "1764547200", "value": [80]}]}}) == [
        {"date": "2025-11-30", "value": 40.0}, {"date": "2025-12-01", "value": 80.0}]
    top, rising = parse_related({"default": {"rankedList": [{"rankedKeyword": [{"query": "a", "value": 100}]}, {"rankedKeyword": [{"query": "b", "value": 250, "formattedValue": "+250%"}, {"query": "c", "value": 9999, "formattedValue": "Breakout"}]}]}})
    assert [r["query"] for r in rising] == ["b", "c"] and rising_value(rising[1]) == 5000.0 and top[0]["query"] == "a"
    assert parse_regions({"default": {"geoMapData": [{"geoCode": "VN-DN", "geoName": "Đà Nẵng", "value": [100]}, {"geoCode": "VN-X", "geoName": "X", "value": [0]}]}}) == [
        {"geo": "VN-DN", "geo_name": "Đà Nẵng", "value": 100.0}]


def test_google_trends_collector(settings, store, monkeypatch):
    settings.collectors["google_trends"]["sleep_seconds"] = 0
    widgets = {"widgets": [
        {"id": "TIMESERIES", "token": "t1", "request": {"r": 1}},
        {"id": "RELATED_QUERIES", "token": "t2", "request": {"r": 2}},
        {"id": "GEO_MAP", "token": "t3", "request": {"r": 3}},
    ]}

    def handler(req: httpx.Request):
        p = req.url.path
        if p.endswith("/explore"):
            return httpx.Response(200, text=")]}'\n" + json.dumps(widgets))
        if p.endswith("/multiline"):
            return httpx.Response(200, text=")]}',\n" + json.dumps({"default": {"timelineData": [{"time": "1764460800", "value": [20]}, {"time": "1764547200", "value": [60]}]}}))
        if p.endswith("/relatedsearches"):
            return httpx.Response(200, text=")]}',\n" + json.dumps({"default": {"rankedList": [{"rankedKeyword": [{"query": "bánh kem đẹp", "value": 100}]}, {"rankedKeyword": [{"query": "bánh kem bắp", "value": 300, "formattedValue": "+300%"}]}]}}))
        if p.endswith("/comparedgeo"):
            return httpx.Response(200, text=")]}',\n" + json.dumps({"default": {"geoMapData": [{"geoCode": "VN-DN", "geoName": "Đà Nẵng", "value": [100]}]}}))
        return httpx.Response(200, text="")

    mock_http(monkeypatch, handler)
    items = list(GoogleTrendsCollector(ctx(settings, store)).collect())
    kinds = {(i.kind, i.title) for i in items}
    assert ("interest", "bánh kem") in kinds and ("rising_query", "bánh kem bắp") in kinds and ("top_query", "bánh kem đẹp") in kinds
    interest = next(i for i in items if i.kind == "interest" and i.title == "bánh kem")
    assert interest.industry_slug == "fnb" and interest.metric == 60 and interest.payload["average"] == 40


def test_autocomplete_marks_new_suggestions(settings, store, monkeypatch):
    settings.collectors["autocomplete"]["engines"] = ["google"]
    answers = [["bánh kem", ["bánh kem bắp", "bánh kem dâu"]], ["bánh kem", ["bánh kem bắp", "bánh kem mặn"]]]
    state = {"i": 0}

    def handler(req):
        q = req.url.params["q"]
        data = answers[state["i"]] if q == "bánh kem" else [q, []]
        return httpx.Response(200, json=data)

    mock_http(monkeypatch, handler)
    first = [i for i in AutocompleteCollector(ctx(settings, store)).collect() if i.payload["seed"] == "bánh kem"]
    assert all(not i.payload["is_new"] for i in first) and first[0].payload["first_run"]
    state["i"] = 1
    second = {i.title: i.payload["is_new"] for i in AutocompleteCollector(ctx(settings, store)).collect() if i.payload["seed"] == "bánh kem"}
    assert second == {"bánh kem bắp": False, "bánh kem mặn": True}
    assert parse_suggestions(["x", ["a", 1, "b"]]) == ["a", "b"]


def test_news_collector(settings, store, monkeypatch):
    rss = """<?xml version="1.0"?><rss version="2.0"><channel><title>Báo test</title>
      <item><title>Bánh kem bắp lên ngôi mùa Noel</title><link>https://news.test/1</link><description>Nhiều tiệm bánh kem…</description><pubDate>Thu, 03 Dec 2026 10:00:00 +0700</pubDate></item>
      <item><title>Tin cũ</title><link>https://news.test/2</link><pubDate>Mon, 01 Jun 2026 10:00:00 +0700</pubDate></item>
    </channel></rss>"""
    mock_http(monkeypatch, lambda req: httpx.Response(200, text=rss))
    items = list(NewsCollector(ctx(settings, store)).collect())
    assert len(items) == 1
    assert items[0].payload["matched"] == ["bánh kem", "bánh kem bắp"] and items[0].industry_slug == "fnb"


def test_youtube_collector(settings, store, monkeypatch):
    settings.youtube_api_key = "yt"
    video = {"id": "v1", "snippet": {"title": "Làm bánh kem bắp", "channelTitle": "Bếp", "publishedAt": "2026-12-01T00:00:00Z"}, "statistics": {"viewCount": "1200"}}

    def handler(req):
        if req.url.path.endswith("/search"):
            return httpx.Response(200, json={"items": [{"id": {"videoId": "v1"}}]})
        return httpx.Response(200, json={"items": [video]})

    mock_http(monkeypatch, handler)
    items = list(YoutubeCollector(ctx(settings, store)).collect())
    assert {i.kind for i in items} == {"trending", "keyword_video"}
    kv = next(i for i in items if i.kind == "keyword_video" and i.payload["keyword"] == "bánh kem")
    assert kv.metric == 1200 and kv.industry_slug == "fnb"


def test_youtube_needs_key(settings, store):
    settings.youtube_api_key = None
    assert "YOUTUBE_API_KEY" in YoutubeCollector(ctx(settings, store)).check()


def test_tiktok_stats_parser():
    html = '<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__" type="application/json">{"__DEFAULT_SCOPE__":{"webapp.challenge-detail":{"challengeInfo":{"stats":{"videoCount":120,"viewCount":45000}}}}}</script>'
    assert parse_stats(html) == {"view_count": 45000.0, "video_count": 120.0}
    assert parse_stats("<html></html>") is None


@pytest.mark.parametrize("name", ["tiktok_hashtag", "shopee"])
def test_vn_collectors_need_proxy(settings, store, name):
    from radar.collectors import REGISTRY

    assert "IP Việt Nam" in REGISTRY[name](ctx(settings, store)).check()
    settings.proxies["vn"] = "http://u:p@proxy.vn:8000"
    assert REGISTRY[name](ctx(settings, store)).check() is None
