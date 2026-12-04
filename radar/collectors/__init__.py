"""Danh sách collector. Thêm nguồn mới: viết lớp con của Collector rồi đăng ký ở đây."""

from radar.collectors.ad_library import AdLibraryCollector
from radar.collectors.autocomplete import AutocompleteCollector
from radar.collectors.base import CollectContext, Collector
from radar.collectors.creative_center import CreativeCenterCollector
from radar.collectors.google_trends import GoogleTrendsCollector
from radar.collectors.news import NewsCollector
from radar.collectors.shopee import ShopeeCollector
from radar.collectors.tiktok_hashtag import TiktokHashtagCollector
from radar.collectors.youtube import YoutubeCollector

REGISTRY: dict[str, type[Collector]] = {
    c.name: c
    for c in (
        CreativeCenterCollector,
        AdLibraryCollector,
        GoogleTrendsCollector,
        YoutubeCollector,
        AutocompleteCollector,
        NewsCollector,
        TiktokHashtagCollector,
        ShopeeCollector,
    )
}

# Tên nguồn trên web (config radar.sources) → các collector ghi vào nguồn đó
SOURCE_TO_COLLECTORS = {
    "creative_center": ["creative_center"],
    "ad_library": ["ad_library"],
    "google_trends": ["google_trends"],
    "youtube": ["youtube"],
    "autocomplete": ["autocomplete", "shopee"],
    "news": ["news"],
    "tiktok": ["tiktok_hashtag"],
    "shopee": ["shopee"],
}

__all__ = ["REGISTRY", "SOURCE_TO_COLLECTORS", "CollectContext", "Collector"]
