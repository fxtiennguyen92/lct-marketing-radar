"""Cấu hình của radar: lấy từ file .env (bí mật, địa chỉ web) và config.yaml (bật/tắt nguồn, lịch chạy).

Mọi giá trị đều có mặc định hợp lý để chạy được ngay với .env tối thiểu:
    RADAR_WEB_URL, RADAR_SECRET, ANTHROPIC_API_KEY
"""

from __future__ import annotations

import copy
import os
import socket
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv

DEFAULT_COLLECTORS: dict[str, dict[str, Any]] = {
    # Không cần IP Việt Nam: lọc quốc gia ngay trên trang
    "creative_center": {
        "enabled": True,
        "country": "VN",
        "periods": [7, 30],
        "kinds": ["hashtag", "song", "creator", "video", "top_ad", "keyword"],
        "max_pages": 3,
        "proxy": None,
    },
    "ad_library": {"enabled": True, "country": "VN", "max_ads_per_query": 60, "scrolls": 4, "proxy": None},
    "google_trends": {
        "enabled": True,
        "geo": "VN",
        "timeframe": "today 3-m",
        "max_keywords": 60,
        "sleep_seconds": 4,
        "regions": True,
        "proxy": None,
    },
    "youtube": {"enabled": True, "region": "VN", "language": "vi", "max_keywords": 15, "days": 7, "proxy": None},
    "autocomplete": {"enabled": True, "engines": ["google", "youtube"], "max_keywords": 80, "expand": False, "proxy": None},
    "news": {"enabled": True, "max_age_days": 3, "proxy": None},
    # Cần IP Việt Nam: để tắt cho tới khi có proxy (proxies.vn)
    "tiktok_hashtag": {"enabled": False, "max_hashtags": 60, "proxy": "vn"},
    "shopee": {"enabled": False, "max_keywords": 40, "proxy": "vn"},
}

DEFAULT_PRICES: dict[str, dict[str, float]] = {
    # Giá USD / 1 triệu token. Kiểm tra lại giá hiện hành của Anthropic rồi sửa trong config.yaml (ai.prices).
}


@dataclass
class Settings:
    web_url: str = "http://localhost:8000"
    secret: str = ""
    host: str = field(default_factory=socket.gethostname)
    data_dir: Path = Path("data")
    timezone: str = "Asia/Ho_Chi_Minh"
    headless: bool = True
    dry_run: bool = False

    anthropic_api_key: str | None = None
    anthropic_base_url: str = "https://api.anthropic.com"
    model_fast: str = "claude-haiku-5-5"
    model_writer: str = "claude-sonnet-5-5"
    model_planner: str = "claude-sonnet-5-5"
    use_batch: bool = True
    batch_poll_seconds: int = 30
    batch_timeout_minutes: int = 120
    prices: dict[str, dict[str, float]] = field(default_factory=lambda: copy.deepcopy(DEFAULT_PRICES))

    embedding_provider: str = "auto"  # auto | local | voyage | openai | lexical
    embedding_model: str | None = None
    voyage_api_key: str | None = None
    openai_api_key: str | None = None

    youtube_api_key: str | None = None

    collectors: dict[str, dict[str, Any]] = field(default_factory=lambda: copy.deepcopy(DEFAULT_COLLECTORS))
    proxies: dict[str, str] = field(default_factory=dict)

    schedule: list[str] = field(default_factory=lambda: ["06:30", "18:30"])
    listen_interval: int = 60
    plan_day: int = 25

    trend_window_days: int = 30
    ai_trends_per_company: int = 15
    ideas_trends_per_company: int = 3
    ideas_per_trend: int = 2
    idea_min_score: float = 0.55

    def collector(self, name: str) -> dict[str, Any]:
        return self.collectors.get(name, {})

    def proxy_for(self, name: str) -> str | None:
        key = self.collector(name).get("proxy")
        if not key:
            return None
        proxy = self.proxies.get(key) or None
        return proxy

    @property
    def db_path(self) -> Path:
        return self.data_dir / "radar.db"


def _bool(value: str | None, default: bool) -> bool:
    if value is None or value == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def load_settings(env_file: str | os.PathLike | None = ".env", config_file: str | os.PathLike | None = "config.yaml") -> Settings:
    if env_file and Path(env_file).exists():
        load_dotenv(env_file, override=True)  # file .env của radar là nguồn cấu hình chính

    s = Settings()
    env = os.environ
    s.web_url = env.get("RADAR_WEB_URL", s.web_url).rstrip("/")
    s.secret = env.get("RADAR_SECRET", s.secret)
    s.host = env.get("RADAR_HOST_NAME", s.host)
    s.data_dir = Path(env.get("RADAR_DATA_DIR", str(s.data_dir)))
    s.headless = _bool(env.get("RADAR_HEADLESS"), s.headless)
    s.anthropic_api_key = env.get("ANTHROPIC_API_KEY") or None
    s.anthropic_base_url = env.get("ANTHROPIC_BASE_URL", s.anthropic_base_url).rstrip("/")
    s.model_fast = env.get("RADAR_MODEL_FAST", s.model_fast)
    s.model_writer = env.get("RADAR_MODEL_WRITER", s.model_writer)
    s.model_planner = env.get("RADAR_MODEL_PLANNER", s.model_writer if "RADAR_MODEL_WRITER" in env else s.model_planner)
    s.use_batch = _bool(env.get("RADAR_USE_BATCH"), s.use_batch)
    s.embedding_provider = env.get("RADAR_EMBEDDINGS", s.embedding_provider)
    s.embedding_model = env.get("RADAR_EMBEDDING_MODEL") or None
    s.voyage_api_key = env.get("VOYAGE_API_KEY") or None
    s.openai_api_key = env.get("OPENAI_API_KEY") or None
    s.youtube_api_key = env.get("YOUTUBE_API_KEY") or None
    if env.get("RADAR_PROXY_VN"):
        s.proxies["vn"] = env["RADAR_PROXY_VN"]

    if config_file and Path(config_file).exists():
        data = yaml.safe_load(Path(config_file).read_text(encoding="utf-8")) or {}
        for name, opts in (data.get("collectors") or {}).items():
            s.collectors.setdefault(name, {}).update(opts or {})
        s.proxies.update({k: v for k, v in (data.get("proxies") or {}).items() if v})
        if data.get("schedule"):
            s.schedule = [str(t) for t in data["schedule"]]
        ai = data.get("ai") or {}
        s.prices.update(ai.get("prices") or {})
        for key in ("model_fast", "model_writer", "model_planner", "use_batch"):
            if key in ai:
                setattr(s, key, ai[key])
        for key in (
            "listen_interval", "plan_day", "trend_window_days", "ai_trends_per_company",
            "ideas_trends_per_company", "ideas_per_trend", "idea_min_score", "timezone",
        ):
            if key in data:
                setattr(s, key, data[key])

    s.data_dir.mkdir(parents=True, exist_ok=True)
    return s
