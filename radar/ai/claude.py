"""Gọi Claude (Anthropic Messages API) với kết quả JSON có cấu trúc, gửi lẻ hoặc theo lô (Message Batches).

- Kết quả luôn qua một "tool" có JSON schema (tool_choice bắt buộc) → không phải đoán JSON trong văn bản.
- Gửi theo lô (RADAR_USE_BATCH=true): rẻ hơn khoảng một nửa, đổi lại phải chờ (thường vài phút, tối đa 24 giờ).
  Radar chạy theo lịch nên chờ được; quá batch_timeout_minutes thì huỷ lô và gọi lẻ.
- Mọi lời gọi được ghi lại (prompt, kết quả, token, chi phí) vào data/radar.db và gửi lên web (Nhật ký AI).
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

import httpx

from radar.settings import Settings
from radar.store import Store

log = logging.getLogger(__name__)
API_VERSION = "2023-06-01"


class AiError(RuntimeError):
    pass


@dataclass
class AiRequest:
    custom_id: str
    purpose: str
    model: str
    system: str
    prompt: str
    tool_name: str
    schema: dict[str, Any]
    max_tokens: int = 4000
    company_id: int | None = None
    meta: dict[str, Any] = field(default_factory=dict)

    def params(self) -> dict[str, Any]:
        return {
            "model": self.model,
            "max_tokens": self.max_tokens,
            # Phần hệ thống giống nhau giữa các lời gọi → đánh dấu cache để rẻ hơn khi đủ dài
            "system": [{"type": "text", "text": self.system, "cache_control": {"type": "ephemeral"}}],
            "messages": [{"role": "user", "content": self.prompt}],
            "tools": [{"name": self.tool_name, "description": "Trả kết quả theo đúng cấu trúc.", "input_schema": self.schema}],
            "tool_choice": {"type": "tool", "name": self.tool_name},
        }


class ClaudeClient:
    def __init__(self, settings: Settings, store: Store, run_uuid: str | None = None,
                 on_call: Callable[[dict], None] | None = None, transport: httpx.BaseTransport | None = None,
                 sleep: Callable[[float], None] = time.sleep):
        self.settings = settings
        self.store = store
        self.run_uuid = run_uuid
        self.on_call = on_call
        self.sleep = sleep
        self.http = httpx.Client(
            base_url=settings.anthropic_base_url,
            timeout=httpx.Timeout(300, connect=20),
            transport=transport,
            headers={"x-api-key": settings.anthropic_api_key or "", "anthropic-version": API_VERSION, "content-type": "application/json"},
        )

    @property
    def configured(self) -> bool:
        return bool(self.settings.anthropic_api_key)

    # ---------------- public ----------------
    def run(self, requests: list[AiRequest]) -> dict[str, dict | None]:
        """Chạy nhiều yêu cầu; trả {custom_id: kết quả JSON hoặc None nếu lỗi}."""
        if not requests:
            return {}
        if not self.configured:
            raise AiError("Chưa có ANTHROPIC_API_KEY trong .env")
        if self.settings.use_batch and len(requests) > 1:
            try:
                return self._batch(requests)
            except AiError as e:
                log.warning("Gửi theo lô thất bại (%s), chuyển sang gọi lẻ.", e)
        return {r.custom_id: self._single(r) for r in requests}

    # ---------------- single ----------------
    def _single(self, req: AiRequest) -> dict | None:
        started = time.time()
        last_error = ""
        for attempt in range(4):
            try:
                res = self.http.post("/v1/messages", json=req.params())
            except httpx.HTTPError as e:
                last_error = str(e)
                self.sleep(5 * (attempt + 1))
                continue
            if res.status_code in (429, 500, 502, 503, 529):
                last_error = f"{res.status_code}: {res.text[:300]}"
                retry = float(res.headers.get("retry-after", 10 * (attempt + 1)))
                self.sleep(min(retry, 90))
                continue
            if res.status_code >= 400:
                last_error = f"{res.status_code}: {res.text[:500]}"
                break
            message = res.json()
            return self._finish(req, message, batch=False, duration_ms=int((time.time() - started) * 1000))
        self._log(req, None, {}, batch=False, status="error", error=last_error, duration_ms=int((time.time() - started) * 1000))
        return None

    # ---------------- batch ----------------
    def _batch(self, requests: list[AiRequest]) -> dict[str, dict | None]:
        by_id = {r.custom_id: r for r in requests}
        res = self.http.post("/v1/messages/batches", json={"requests": [{"custom_id": r.custom_id, "params": r.params()} for r in requests]})
        if res.status_code >= 400:
            raise AiError(f"Tạo lô lỗi {res.status_code}: {res.text[:300]}")
        batch = res.json()
        batch_id = batch["id"]
        log.info("Đã gửi lô %s (%d yêu cầu), đang chờ kết quả…", batch_id, len(requests))
        deadline = time.time() + self.settings.batch_timeout_minutes * 60
        while batch.get("processing_status") != "ended":
            if time.time() > deadline:
                self.http.post(f"/v1/messages/batches/{batch_id}/cancel")
                raise AiError(f"Lô {batch_id} chưa xong sau {self.settings.batch_timeout_minutes} phút")
            self.sleep(self.settings.batch_poll_seconds)
            r = self.http.get(f"/v1/messages/batches/{batch_id}")
            if r.status_code >= 400:
                raise AiError(f"Kiểm tra lô lỗi {r.status_code}: {r.text[:300]}")
            batch = r.json()

        results: dict[str, dict | None] = {cid: None for cid in by_id}
        r = self.http.get(batch["results_url"])
        if r.status_code >= 400:
            raise AiError(f"Tải kết quả lô lỗi {r.status_code}")
        for line in r.text.splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            req = by_id.get(row.get("custom_id"))
            if not req:
                continue
            result = row.get("result", {})
            if result.get("type") == "succeeded":
                results[req.custom_id] = self._finish(req, result["message"], batch=True, duration_ms=None)
            else:
                self._log(req, None, {}, batch=True, status=result.get("type", "error"), error=json.dumps(result.get("error"), ensure_ascii=False)[:500], duration_ms=None)
        return results

    # ---------------- helpers ----------------
    def _finish(self, req: AiRequest, message: dict, *, batch: bool, duration_ms: int | None) -> dict | None:
        output = next((b.get("input") for b in message.get("content", []) if b.get("type") == "tool_use"), None)
        status = "ok" if isinstance(output, dict) else "error"
        self._log(req, output if output is not None else message, message.get("usage", {}), batch=batch, status=status,
                  error=None if status == "ok" else "Không nhận được kết quả có cấu trúc", duration_ms=duration_ms)
        return output if isinstance(output, dict) else None

    def cost(self, model: str, usage: dict, batch: bool) -> float | None:
        price = self.settings.prices.get(model)
        if not price or "input" not in price or "output" not in price:
            return None
        cache_read = price.get("cache_read", price["input"] * 0.1)
        cache_write = price.get("cache_write", price["input"] * 1.25)
        total = (
            usage.get("input_tokens", 0) * price["input"]
            + usage.get("output_tokens", 0) * price["output"]
            + usage.get("cache_read_input_tokens", 0) * cache_read
            + usage.get("cache_creation_input_tokens", 0) * cache_write
        ) / 1_000_000
        return round(total * (0.5 if batch else 1.0), 6)

    def _log(self, req: AiRequest, output: Any, usage: dict, *, batch: bool, status: str, error: str | None, duration_ms: int | None) -> None:
        record = {
            "external_key": f"{self.run_uuid or 'manual'}:{req.custom_id}:{uuid.uuid4().hex[:8]}",
            "run_uuid": self.run_uuid,
            "company_id": req.company_id,
            "purpose": req.purpose,
            "model": req.model,
            "batch": batch,
            "prompt": f"[system]\n{req.system}\n\n[user]\n{req.prompt}",
            "response": json.dumps(output, ensure_ascii=False, indent=2) if output is not None else None,
            "input_tokens": usage.get("input_tokens", 0),
            "output_tokens": usage.get("output_tokens", 0),
            "cache_read_tokens": usage.get("cache_read_input_tokens", 0),
            "cache_write_tokens": usage.get("cache_creation_input_tokens", 0),
            "cost_usd": self.cost(req.model, usage, batch),
            "duration_ms": duration_ms,
            "status": status,
            "error": error,
            "called_at": datetime.now(timezone.utc).isoformat(),
        }
        self.store.log_ai_call(record)
        if self.on_call:
            self.on_call(record)
