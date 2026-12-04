"""Gợi ý tìm kiếm (autocomplete) của Google và YouTube cho từ khoá ngách: người Việt đang gõ gì.

Không cần IP Việt Nam (tham số hl=vi, gl=vn). So với lần chạy trước để đánh dấu gợi ý MỚI xuất hiện —
đó là tín hiệu nhu cầu mới của ngách.
"""

from __future__ import annotations

from collections.abc import Iterable

import httpx

from radar.collectors.base import Collector
from radar.models import RawItem
from radar.textnorm import norm_phrase

ENDPOINTS = {
    "google": ("https://suggestqueries.google.com/complete/search", {"client": "firefox", "hl": "vi", "gl": "vn"}),
    "youtube": ("https://suggestqueries.google.com/complete/search", {"client": "firefox", "hl": "vi", "gl": "vn", "ds": "yt"}),
}


def parse_suggestions(data) -> list[str]:
    """Định dạng client=firefox: ["từ khoá", ["gợi ý 1", "gợi ý 2", ...]]"""
    if isinstance(data, list) and len(data) > 1 and isinstance(data[1], list):
        return [s for s in data[1] if isinstance(s, str)]
    return []


class AutocompleteCollector(Collector):
    name = "autocomplete"
    source = "autocomplete"

    def seeds(self, value: str) -> list[str]:
        seeds = [value]
        if self.opts.get("expand"):
            # Mở rộng kiểu "bánh kem a", "bánh kem b"… để thấy nhiều gợi ý hơn (tốn nhiều request hơn)
            seeds += [f"{value} {c}" for c in "abcdghklmnpstv"]
        return seeds

    def collect(self) -> Iterable[RawItem]:
        engines = [e for e in self.opts.get("engines", ["google", "youtube"]) if e in ENDPOINTS]
        keywords = self.ctx.unique_values("keyword", int(self.opts.get("max_keywords", 80)))
        errors: list[str] = []
        with self.http() as http:
            for engine in engines:
                url, params = ENDPOINTS[engine]
                for sv in keywords:
                    previous = set(self.ctx.store.get(f"autocomplete:{engine}:{norm_phrase(sv.value)}", []))
                    current: list[str] = []
                    for seed in self.seeds(sv.value):
                        try:
                            res = http.get(url, params={**params, "q": seed})
                            res.raise_for_status()
                            current += [s for s in parse_suggestions(res.json()) if s not in current]
                        except (httpx.HTTPError, ValueError) as e:
                            errors.append(f"{engine} · {seed}: {e}")
                    for pos, s in enumerate(current, start=1):
                        if norm_phrase(s) == norm_phrase(sv.value) or self.ctx.excluded(s):
                            continue
                        is_new = bool(previous) and norm_phrase(s) not in previous
                        yield self.item(engine, f"{sv.value}:{s}", {"seed": sv.value, "suggestion": s, "position": pos, "is_new": is_new, "first_run": not previous},
                                        title=s, metric=float(pos), industry_slug=sv.industry_slug, company_id=sv.company_id)
                    if current:
                        self.ctx.store.put(f"autocomplete:{engine}:{norm_phrase(sv.value)}", sorted(previous | {norm_phrase(s) for s in current}))
        if errors:
            self.ctx.notes["errors"] = errors[:30]
