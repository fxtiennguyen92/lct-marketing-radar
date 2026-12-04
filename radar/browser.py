"""Trình duyệt tự động (Playwright) cho các trang không có API công khai.

Cách làm chung: mở trang như người dùng thật, rồi "nghe" các response JSON mà chính trang đó gọi về.
Cách này bền hơn đọc chữ trên giao diện, vì giao diện đổi thường xuyên còn JSON ít đổi hơn.

Cài một lần trên máy chạy radar:  playwright install chromium
"""

from __future__ import annotations

import contextlib
import logging
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

from radar.jsonwalk import parse_json_lenient

log = logging.getLogger(__name__)


def playwright_proxy(proxy: str | None) -> dict | None:
    """'http://user:pass@host:port' → dạng Playwright cần."""
    if not proxy:
        return None
    u = urlparse(proxy)
    out: dict[str, Any] = {"server": f"{u.scheme or 'http'}://{u.hostname}:{u.port}" if u.port else f"{u.scheme or 'http'}://{u.hostname}"}
    if u.username:
        out["username"] = u.username
        out["password"] = u.password or ""
    return out


@dataclass
class Captured:
    url: str
    status: int
    data: list[Any]
    request_headers: dict[str, str] = field(default_factory=dict)


@contextlib.contextmanager
def open_page(*, proxy: str | None = None, headless: bool = True, locale: str = "vi-VN") -> Iterator[Any]:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as e:  # pragma: no cover
        raise RuntimeError("Chưa cài Playwright: pip install playwright && playwright install chromium") from e

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=headless, proxy=playwright_proxy(proxy))
        context = browser.new_context(locale=locale, timezone_id="Asia/Ho_Chi_Minh", viewport={"width": 1366, "height": 900})
        page = context.new_page()
        try:
            yield page
        finally:
            context.close()
            browser.close()


class Capture(list):
    """Danh sách response đã bắt; gọi stop() để thôi nghe."""

    def __init__(self, page: Any):
        super().__init__()
        self._page = page
        self._handler: Callable | None = None

    def stop(self) -> None:
        if self._handler is not None:
            try:
                self._page.remove_listener("response", self._handler)
            except Exception:  # noqa: BLE001
                pass
            self._handler = None


def capture_json(page: Any, url_filter: Callable[[str], bool]) -> Capture:
    """Bắt mọi response JSON có URL thoả url_filter, kể từ lúc gọi hàm này."""
    captured = Capture(page)

    def on_response(response: Any) -> None:
        url = response.url
        if not url_filter(url):
            return
        try:
            text = response.text()
        except Exception:  # noqa: BLE001 - response đã bị huỷ, bỏ qua
            return
        data = parse_json_lenient(text)
        if data:
            try:
                headers = response.request.all_headers()
            except Exception:  # noqa: BLE001
                headers = {}
            captured.append(Captured(url=url, status=response.status, data=data, request_headers=headers))

    page.on("response", on_response)
    captured._handler = on_response
    return captured


def scroll(page: Any, times: int = 3, wait_ms: int = 1500) -> None:
    for _ in range(times):
        page.mouse.wheel(0, 4000)
        page.wait_for_timeout(wait_ms)
