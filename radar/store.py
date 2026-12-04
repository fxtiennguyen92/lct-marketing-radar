"""Kho dữ liệu trên máy chạy radar (SQLite, mặc định data/radar.db).

- raw_items: TOÀN BỘ dữ liệu thô, giữ mãi (web chỉ giữ vài tháng). Đây là tài sản dữ liệu lịch sử.
- outbox: mọi thứ cần gửi lên web. Gửi lỗi (mất mạng, web bảo trì) thì giữ lại, lần sau gửi tiếp.
- kv: trạng thái nhỏ (gợi ý tìm kiếm lần trước, cấu hình web gần nhất, lịch đã chạy…).
- embeddings: cache vector để không tính lại.

Có thể mở file này bằng Datasette (`datasette data/radar.db`) để tự khám phá dữ liệu thô.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterable, Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

from radar.models import RawItem

SCHEMA = """
CREATE TABLE IF NOT EXISTS raw_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,
    kind TEXT NOT NULL,
    external_key TEXT NOT NULL,
    collected_date TEXT NOT NULL,
    collected_at TEXT NOT NULL,
    industry_slug TEXT,
    company_id INTEGER,
    title TEXT,
    metric REAL,
    payload TEXT NOT NULL,
    run_uuid TEXT,
    UNIQUE (source, kind, external_key, collected_date)
);
CREATE INDEX IF NOT EXISTS raw_items_lookup ON raw_items (source, kind, collected_date);

CREATE TABLE IF NOT EXISTS outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    endpoint TEXT NOT NULL,
    body TEXT NOT NULL,
    created_at TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT
);

CREATE TABLE IF NOT EXISTS kv (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS embeddings (
    key TEXT PRIMARY KEY,
    vector TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ai_calls (
    external_key TEXT PRIMARY KEY,
    run_uuid TEXT,
    company_id INTEGER,
    purpose TEXT,
    model TEXT,
    batch INTEGER,
    input_tokens INTEGER,
    output_tokens INTEGER,
    cost_usd REAL,
    status TEXT,
    called_at TEXT,
    prompt TEXT,
    response TEXT
);

CREATE TABLE IF NOT EXISTS ideas_log (
    company_id INTEGER NOT NULL,
    trend_key TEXT NOT NULL,
    created_date TEXT NOT NULL,
    PRIMARY KEY (company_id, trend_key, created_date)
);

CREATE TABLE IF NOT EXISTS plans_log (
    company_id INTEGER NOT NULL,
    month TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (company_id, month)
);
"""


class Store:
    def __init__(self, path: str | Path):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self.db = sqlite3.connect(self.path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL") if self.path != ":memory:" else None
        self.db.executescript(SCHEMA)
        self.db.commit()

    # ---------------- raw items ----------------
    def save_raw(self, items: Iterable[RawItem], run_uuid: str | None = None) -> int:
        rows = [
            (
                i.source, i.kind, i.external_key[:191], i.collected_date, i.collected_at.isoformat(), i.industry_slug,
                i.company_id, i.title, i.metric, json.dumps(i.payload, ensure_ascii=False, default=str), run_uuid,
            )
            for i in items
        ]
        with self._lock:
            self.db.executemany(
                """INSERT INTO raw_items (source, kind, external_key, collected_date, collected_at, industry_slug, company_id, title, metric, payload, run_uuid)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT (source, kind, external_key, collected_date) DO UPDATE SET
                     collected_at=excluded.collected_at, industry_slug=excluded.industry_slug, company_id=excluded.company_id,
                     title=excluded.title, metric=excluded.metric, payload=excluded.payload, run_uuid=excluded.run_uuid""",
                rows,
            )
            self.db.commit()
        return len(rows)

    def raw_since(self, since_date: str, sources: Iterable[str] | None = None) -> Iterator[RawItem]:
        sql = "SELECT * FROM raw_items WHERE collected_date >= ?"
        args: list[Any] = [since_date]
        if sources:
            src = list(sources)
            sql += f" AND source IN ({','.join('?' * len(src))})"
            args += src
        sql += " ORDER BY collected_at"
        for r in self.db.execute(sql, args):
            yield RawItem(
                source=r["source"], kind=r["kind"], external_key=r["external_key"],
                collected_at=datetime.fromisoformat(r["collected_at"]), payload=json.loads(r["payload"]),
                title=r["title"], metric=r["metric"], industry_slug=r["industry_slug"], company_id=r["company_id"],
            )

    def raw_count(self) -> int:
        return self.db.execute("SELECT count(*) FROM raw_items").fetchone()[0]

    # ---------------- outbox ----------------
    def outbox_add(self, endpoint: str, body: dict) -> None:
        with self._lock:
            self.db.execute(
                "INSERT INTO outbox (endpoint, body, created_at) VALUES (?,?,?)",
                (endpoint, json.dumps(body, ensure_ascii=False, default=str), datetime.now().isoformat()),
            )
            self.db.commit()

    def outbox_pending(self) -> list[sqlite3.Row]:
        return list(self.db.execute("SELECT * FROM outbox ORDER BY id"))

    def outbox_done(self, row_id: int) -> None:
        with self._lock:
            self.db.execute("DELETE FROM outbox WHERE id = ?", (row_id,))
            self.db.commit()

    def outbox_failed(self, row_id: int, error: str) -> None:
        with self._lock:
            self.db.execute("UPDATE outbox SET attempts = attempts + 1, last_error = ? WHERE id = ?", (error[:2000], row_id))
            self.db.commit()

    # ---------------- kv ----------------
    def get(self, key: str, default: Any = None) -> Any:
        row = self.db.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
        return json.loads(row["value"]) if row else default

    def put(self, key: str, value: Any) -> None:
        with self._lock:
            self.db.execute(
                "INSERT INTO kv (key, value, updated_at) VALUES (?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                (key, json.dumps(value, ensure_ascii=False, default=str), datetime.now().isoformat()),
            )
            self.db.commit()

    # ---------------- embeddings ----------------
    def get_vectors(self, keys: list[str]) -> dict[str, list[float]]:
        out: dict[str, list[float]] = {}
        for i in range(0, len(keys), 500):
            chunk = keys[i:i + 500]
            for r in self.db.execute(f"SELECT key, vector FROM embeddings WHERE key IN ({','.join('?' * len(chunk))})", chunk):
                out[r["key"]] = json.loads(r["vector"])
        return out

    def put_vectors(self, vectors: dict[str, list[float]]) -> None:
        with self._lock:
            self.db.executemany(
                "INSERT OR REPLACE INTO embeddings (key, vector) VALUES (?,?)",
                [(k, json.dumps([round(x, 6) for x in v])) for k, v in vectors.items()],
            )
            self.db.commit()

    # ---------------- AI log, ideas, plans ----------------
    def log_ai_call(self, record: dict) -> None:
        with self._lock:
            self.db.execute(
                """INSERT OR REPLACE INTO ai_calls (external_key, run_uuid, company_id, purpose, model, batch, input_tokens, output_tokens, cost_usd, status, called_at, prompt, response)
                   VALUES (:external_key, :run_uuid, :company_id, :purpose, :model, :batch, :input_tokens, :output_tokens, :cost_usd, :status, :called_at, :prompt, :response)""",
                {k: record.get(k) for k in ("external_key", "run_uuid", "company_id", "purpose", "model", "batch", "input_tokens", "output_tokens", "cost_usd", "status", "called_at", "prompt", "response")},
            )
            self.db.commit()

    def idea_exists_since(self, company_id: int, trend_key: str, since_date: str) -> bool:
        return self.db.execute(
            "SELECT 1 FROM ideas_log WHERE company_id = ? AND trend_key = ? AND created_date >= ?", (company_id, trend_key, since_date)
        ).fetchone() is not None

    def log_idea(self, company_id: int, trend_key: str, date: str) -> None:
        with self._lock:
            self.db.execute("INSERT OR IGNORE INTO ideas_log VALUES (?,?,?)", (company_id, trend_key, date))
            self.db.commit()

    def plan_exists(self, company_id: int, month: str) -> bool:
        return self.db.execute("SELECT 1 FROM plans_log WHERE company_id = ? AND month = ?", (company_id, month)).fetchone() is not None

    def log_plan(self, company_id: int, month: str) -> None:
        with self._lock:
            self.db.execute("INSERT OR REPLACE INTO plans_log VALUES (?,?,?)", (company_id, month, datetime.now().isoformat()))
            self.db.commit()
