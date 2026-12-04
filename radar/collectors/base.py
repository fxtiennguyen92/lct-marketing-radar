"""Khung chung cho các collector (bộ thu thập của từng nguồn)."""

from __future__ import annotations

import logging
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from radar.models import RawItem
from radar.settings import Settings
from radar.store import Store
from radar.textnorm import contains_term, norm_key

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)


@dataclass
class SourceValue:
    """Một giá trị nguồn (từ khoá, hashtag, RSS…) kèm phạm vi: hệ thống / ngành / công ty."""

    value: str
    type: str
    industry_slug: str | None = None
    company_id: int | None = None
    label: str | None = None


@dataclass
class CollectContext:
    settings: Settings
    web_config: dict[str, Any]
    store: Store
    now: datetime = field(default_factory=lambda: datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")))
    notes: dict[str, Any] = field(default_factory=dict)  # ghi chú của collector, hiện ở "chi tiết" bước trên web

    @property
    def industries(self) -> dict[int, dict]:
        return {i["id"]: i for i in self.web_config.get("industries", [])}

    def industry_slug(self, industry_id: int | None) -> str | None:
        return self.industries.get(industry_id, {}).get("slug") if industry_id else None

    @property
    def companies(self) -> list[dict]:
        return self.web_config.get("companies", [])

    def sources(self, type_: str) -> list[SourceValue]:
        """Mọi nguồn cùng loại ở 3 tầng. Nguồn công ty gắn thêm ngành của công ty đó."""
        company_industry = {c["id"]: self.industry_slug(c.get("industry_id")) for c in self.companies}
        enabled_companies = set(company_industry)
        out: list[SourceValue] = []
        for s in self.web_config.get("sources", []):
            if s.get("type") != type_:
                continue
            if s.get("company_id") and s["company_id"] not in enabled_companies:
                continue
            industry = self.industry_slug(s.get("industry_id")) or (company_industry.get(s["company_id"]) if s.get("company_id") else None)
            out.append(SourceValue(value=str(s["value"]).strip(), type=type_, industry_slug=industry, company_id=s.get("company_id"), label=s.get("label")))
        return out

    def unique_values(self, type_: str, limit: int | None = None) -> list[SourceValue]:
        """Gộp giá trị trùng (không dấu, không phân biệt hoa thường). Ưu tiên bản gắn ngành."""
        seen: dict[str, SourceValue] = {}
        for sv in sorted(self.sources(type_), key=lambda s: (s.company_id is not None, s.industry_slug is None)):
            k = norm_key(sv.value)
            if k and k not in seen:
                seen[k] = sv
        values = list(seen.values())
        return values[:limit] if limit else values

    def excluded(self, text: str) -> bool:
        return any(contains_term(text, s.value) for s in self.sources("exclude"))

    def industry_by_cc_name(self, name: str | None) -> str | None:
        """Ánh xạ tên ngành của Creative Center (vd "Food & Beverage") sang ngành trong hệ thống."""
        if not name:
            return None
        for s in self.sources("cc_industry"):
            if s.industry_slug and norm_key(s.value) == norm_key(name):
                return s.industry_slug
        return None


class Collector:
    """Một nguồn dữ liệu. Lỗi ở một collector không làm hỏng cả lần chạy."""

    name: str = "base"
    source: str = "base"
    needs_vn_ip: bool = False

    def __init__(self, ctx: CollectContext):
        self.ctx = ctx
        self.opts = ctx.settings.collector(self.name)
        self.log = logging.getLogger(f"radar.collect.{self.name}")
        self.proxy = ctx.settings.proxy_for(self.name)

    def check(self) -> str | None:
        """Lý do không chạy được (thiếu key, thiếu proxy…), None nếu chạy được."""
        if self.needs_vn_ip and not self.proxy:
            return "Cần IP Việt Nam: đặt proxies.vn trong config.yaml hoặc RADAR_PROXY_VN trong .env"
        return None

    def collect(self) -> Iterable[RawItem]:  # pragma: no cover - lớp con cài đặt
        raise NotImplementedError

    def http(self, **kwargs: Any) -> httpx.Client:
        headers = {"User-Agent": UA, "Accept-Language": "vi-VN,vi;q=0.9,en;q=0.6"}
        headers.update(kwargs.pop("headers", {}))
        return httpx.Client(proxy=self.proxy, timeout=httpx.Timeout(30, connect=15), headers=headers, follow_redirects=True, **kwargs)

    def item(self, kind: str, key: str, payload: dict, **kw: Any) -> RawItem:
        return RawItem(source=self.source, kind=kind, external_key=key, collected_at=self.ctx.now, payload=payload, **kw)
