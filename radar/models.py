"""Kiểu dữ liệu dùng chung."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any


@dataclass
class RawItem:
    """Một bản ghi thô từ một nguồn. external_key ổn định giữa các lần thu (để theo dõi theo thời gian)."""

    source: str
    kind: str
    external_key: str
    collected_at: datetime
    payload: dict[str, Any]
    title: str | None = None
    metric: float | None = None
    industry_slug: str | None = None
    company_id: int | None = None

    @property
    def collected_date(self) -> str:
        return self.collected_at.date().isoformat()

    def to_api(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "kind": self.kind,
            "external_key": self.external_key[:191],
            "collected_at": self.collected_at.isoformat(),
            "collected_date": self.collected_date,
            "industry_slug": self.industry_slug,
            "company_id": self.company_id,
            "title": (self.title or "")[:500] or None,
            "metric": self.metric,
            "payload": self.payload,
        }

    def ref(self) -> dict[str, str]:
        return {"source": self.source, "kind": self.kind, "external_key": self.external_key[:191], "collected_date": self.collected_date}


@dataclass
class Trend:
    key: str
    label: str
    kind: str
    industry_slug: str | None = None
    topic: str | None = None
    sources: list[str] = field(default_factory=list)
    points: dict[str, float] = field(default_factory=dict)  # date -> value
    latest_value: float | None = None
    velocity: float | None = None
    stage: str | None = None
    post_before: str | None = None
    first_seen_at: datetime | None = None
    last_seen_at: datetime | None = None
    meta: dict[str, Any] = field(default_factory=dict)
    raw_refs: list[dict[str, str]] = field(default_factory=list)

    def add_source(self, source: str) -> None:
        if source not in self.sources:
            self.sources.append(source)

    def text(self) -> str:
        """Văn bản đại diện để so mức tương đồng."""
        parts = [self.label, self.topic or "", str(self.meta.get("seed") or ""), str(self.meta.get("industry_name") or "")]
        return " · ".join(p for p in parts if p)

    def topic_text(self) -> str:
        """Văn bản để gom chủ đề: chỉ tên và từ khoá gốc (không kèm tên ngành, vì mọi trend cùng ngành đều có)."""
        return " · ".join(p for p in (self.label.lstrip("#♪ "), str(self.meta.get("seed") or "")) if p)

    def to_api(self) -> dict[str, Any]:
        d = asdict(self)
        d["points"] = [{"date": k, "value": v} for k, v in sorted(self.points.items())]
        d["first_seen_at"] = self.first_seen_at.isoformat() if self.first_seen_at else None
        d["last_seen_at"] = self.last_seen_at.isoformat() if self.last_seen_at else None
        d["raw_refs"] = self.raw_refs[-200:]
        return d
