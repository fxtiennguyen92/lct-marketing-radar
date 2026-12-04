from __future__ import annotations

import hashlib
import hmac
import json
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx
import pytest

from radar.settings import Settings
from radar.store import Store

TZ = ZoneInfo("Asia/Ho_Chi_Minh")


@pytest.fixture
def settings(tmp_path) -> Settings:
    s = Settings(web_url="http://web.test", secret="s3cret", data_dir=tmp_path, anthropic_api_key="test-key", embedding_provider="lexical")
    s.use_batch = False
    s.prices = {"claude-haiku-5-5": {"input": 1.0, "output": 5.0}, "claude-sonnet-5-5": {"input": 3.0, "output": 15.0}}
    return s


@pytest.fixture
def store() -> Store:
    return Store(":memory:")


def web_config(**over) -> dict:
    cfg = {
        "server_time": "2026-12-04T10:00:00+07:00",
        "settings": {"raw_retention_days": 90, "max_batch": 500},
        "industries": [
            {"id": 1, "slug": "fnb", "name": "Ăn uống (F&B)", "description": "Quán ăn, tiệm bánh", "seasonal_events": [{"name": "Noel", "month": 12, "day": 24, "lead_days": 21}],
             "banned_terms": ["chữa bệnh"], "content_formats": ["Video làm món"]},
            {"id": 2, "slug": "my-pham", "name": "Mỹ phẩm", "description": "", "seasonal_events": [], "banned_terms": ["trị mụn"], "content_formats": []},
        ],
        "sources": [
            {"id": 1, "scope": "system", "company_id": None, "industry_id": None, "type": "rss", "value": "https://news.test/rss", "label": "Báo test"},
            {"id": 2, "scope": "industry", "company_id": None, "industry_id": 1, "type": "keyword", "value": "bánh kem", "label": None},
            {"id": 3, "scope": "industry", "company_id": None, "industry_id": 1, "type": "cc_industry", "value": "Food & Beverage", "label": None},
            {"id": 4, "scope": "company", "company_id": 10, "industry_id": None, "type": "keyword", "value": "bánh kem bắp", "label": None},
            {"id": 5, "scope": "industry", "company_id": None, "industry_id": 2, "type": "keyword", "value": "kem chống nắng", "label": None},
            {"id": 6, "scope": "system", "company_id": None, "industry_id": None, "type": "exclude", "value": "cờ bạc", "label": None},
        ],
        "companies": [
            {"id": 10, "name": "Tiệm bánh Sen", "website": None, "brand_keywords": ["Sen Bakery"], "industry_id": 1,
             "profile": {"industry": "Ăn uống (F&B)", "niche": "bánh kem sinh nhật", "products": "bánh kem bắp, bánh kem trái cây", "region": "Đà Nẵng",
                         "production_capacity": "3 video mỗi tuần"},
             "competitors": [{"id": 1, "name": "Tiệm Mai", "facebook_page": "123456789", "tiktok_handle": None, "website": None, "notes": None}],
             "feedback": []},
        ],
        "hidden_trend_keys": [],
        "pinned_trend_keys": [],
    }
    cfg.update(over)
    return cfg


class FakeWeb:
    """Giả lập /radar-api: kiểm tra chữ ký và ghi lại mọi request."""

    def __init__(self, secret: str, config: dict):
        self.secret = secret
        self.config = config
        self.calls: list[tuple[str, str, dict]] = []
        self.commands: list[dict] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        endpoint = request.url.path.split("/radar-api", 1)[1]
        body = request.content.decode()
        ts = request.headers["X-Radar-Timestamp"]
        expected = hmac.new(self.secret.encode(), f"{ts}\n{request.method}\n{endpoint}\n{hashlib.sha256(body.encode()).hexdigest()}".encode(), hashlib.sha256).hexdigest()
        if request.headers["X-Radar-Signature"] != expected:
            return httpx.Response(401, json={"ok": False})
        data = json.loads(body) if body else {}
        self.calls.append((request.method, endpoint, data))
        if endpoint == "/config":
            return httpx.Response(200, json=self.config)
        if endpoint == "/commands/next":
            return httpx.Response(200, json={"command": self.commands.pop(0) if self.commands else None})
        return httpx.Response(200, json={"ok": True})

    def endpoints(self) -> list[str]:
        return [e for _, e, _ in self.calls]

    def payloads(self, endpoint: str, key: str) -> list:
        return [x for _, e, d in self.calls if e == endpoint for x in d.get(key, [])]


def tool_response(name: str, data: dict, usage=(100, 50)) -> dict:
    return {"id": "msg_1", "type": "message", "content": [{"type": "tool_use", "id": "tu_1", "name": name, "input": data}],
            "usage": {"input_tokens": usage[0], "output_tokens": usage[1]}}


def now() -> datetime:
    return datetime(2026, 12, 4, 9, 0, tzinfo=TZ)
