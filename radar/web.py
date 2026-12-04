"""Nói chuyện với lct-marketing qua /radar-api, mọi request đều ký HMAC-SHA256.

Chuỗi được ký (giống hệt App\\Modules\\Radar\\Support\\Signature bên Laravel):
    "{timestamp}\\n{METHOD}\\n{endpoint}\\n{sha256(body)}"
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import time
from pathlib import Path
from typing import Any

import httpx

from radar.store import Store

log = logging.getLogger(__name__)


class WebError(RuntimeError):
    pass


def canonical(timestamp: str, method: str, endpoint: str, body: str) -> str:
    endpoint = "/" + endpoint.lstrip("/")
    return f"{timestamp}\n{method.upper()}\n{endpoint}\n{hashlib.sha256(body.encode('utf-8')).hexdigest()}"


def sign(secret: str, timestamp: str, method: str, endpoint: str, body: str) -> str:
    return hmac.new(secret.encode("utf-8"), canonical(timestamp, method, endpoint, body).encode("utf-8"), hashlib.sha256).hexdigest()


class WebClient:
    def __init__(self, base_url: str, secret: str, store: Store, *, dry_run: bool = False, dry_dir: Path | None = None,
                 transport: httpx.BaseTransport | None = None, max_batch: int = 400):
        self.base = base_url.rstrip("/") + "/radar-api"
        self.secret = secret
        self.store = store
        self.dry_run = dry_run
        self.dry_dir = dry_dir or Path("dry-run")
        self.max_batch = max_batch
        self.http = httpx.Client(timeout=httpx.Timeout(60, connect=15), transport=transport, follow_redirects=False)

    # ---------------- low level ----------------
    def request(self, method: str, endpoint: str, data: dict | None = None) -> dict:
        if not self.secret:
            raise WebError("Chưa đặt RADAR_SECRET trong .env (phải giống RADAR_SECRET của web).")
        body = "" if method == "GET" else json.dumps(data or {}, ensure_ascii=False, default=str)
        ts = str(int(time.time()))
        headers = {
            "X-Radar-Timestamp": ts,
            "X-Radar-Signature": sign(self.secret, ts, method, endpoint, body),
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        last: Exception | None = None
        for attempt in range(3):
            try:
                res = self.http.request(method, self.base + endpoint, content=body.encode("utf-8") if body else None, headers=headers)
            except httpx.HTTPError as e:
                last = e
                time.sleep(2 * (attempt + 1))
                continue
            if res.status_code == 401:
                raise WebError(f"Web từ chối chữ ký (401): {res.text[:300]}. Kiểm tra RADAR_SECRET và giờ hệ thống của máy.")
            if res.status_code == 404:
                raise WebError("Web trả 404 cho /radar-api: chưa đặt RADAR_SECRET trên web, module Radar đang tắt, hoặc sai RADAR_WEB_URL.")
            if res.status_code >= 500 or res.status_code == 429:
                last = WebError(f"Web lỗi {res.status_code}: {res.text[:300]}")
                time.sleep(3 * (attempt + 1))
                continue
            if res.status_code >= 400:
                raise WebError(f"Web trả lỗi {res.status_code} cho {endpoint}: {res.text[:500]}")
            return res.json()
        raise WebError(f"Không gửi được tới web ({endpoint}): {last}")

    # ---------------- high level ----------------
    def get_config(self) -> dict:
        if self.dry_run and not self.secret:
            cached = self.store.get("web_config")
            if cached:
                return cached
            raise WebError("Chạy thử (--dry-run) cần RADAR_SECRET để lấy cấu hình, hoặc một lần chạy trước đã lưu cấu hình.")
        try:
            cfg = self.request("GET", "/config")
            self.store.put("web_config", cfg)
            return cfg
        except WebError:
            cached = self.store.get("web_config")
            if cached:
                log.warning("Không lấy được cấu hình mới từ web, dùng bản đã lưu lần trước.")
                return cached
            raise

    def send(self, endpoint: str, body: dict) -> None:
        """Gửi qua outbox: lỗi thì giữ lại để lần sau gửi tiếp."""
        if self.dry_run:
            self.dry_dir.mkdir(parents=True, exist_ok=True)
            name = f"{int(time.time() * 1000)}-{endpoint.strip('/').replace('/', '_')}.json"
            (self.dry_dir / name).write_text(json.dumps(body, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
            return
        self.store.outbox_add(endpoint, body)

    def send_batches(self, endpoint: str, key: str, items: list[dict], extra: dict | None = None) -> int:
        for i in range(0, len(items), self.max_batch):
            self.send(endpoint, {**(extra or {}), key: items[i:i + self.max_batch]})
        return len(items)

    def flush(self) -> tuple[int, int]:
        """Gửi mọi thứ trong outbox theo thứ tự. Dừng ở lỗi đầu tiên để giữ đúng thứ tự (trend trước điểm…)."""
        if self.dry_run:
            return 0, 0
        sent = failed = 0
        for row in self.store.outbox_pending():
            try:
                self.request("POST", row["endpoint"], json.loads(row["body"]))
                self.store.outbox_done(row["id"])
                sent += 1
            except WebError as e:
                self.store.outbox_failed(row["id"], str(e))
                failed += 1
                log.error("Gửi %s thất bại, sẽ thử lại lần sau: %s", row["endpoint"], e)
                break
        return sent, failed

    def report_run(self, data: dict[str, Any]) -> None:
        """Báo trạng thái lần chạy: gửi thẳng (không qua outbox) để admin thấy ngay; lỗi thì bỏ qua."""
        if self.dry_run:
            self.send("/runs", data)
            return
        try:
            self.request("POST", "/runs", data)
        except WebError as e:
            log.warning("Không báo được trạng thái lần chạy lên web: %s", e)
            self.store.outbox_add("/runs", data)

    def next_command(self) -> dict | None:
        return self.request("POST", "/commands/next", {}).get("command")

    def finish_command(self, command_id: int, status: str, result: dict) -> None:
        self.request("POST", f"/commands/{command_id}/finish", {"status": status, "result": result})
