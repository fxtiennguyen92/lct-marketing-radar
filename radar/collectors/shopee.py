"""Gợi ý tìm kiếm trên Shopee — CẦN IP VIỆT NAM, mặc định tắt. Ghi vào nguồn "Gợi ý tìm kiếm", loại "shopee"."""

from __future__ import annotations

from collections.abc import Iterable

from radar.collectors.base import Collector
from radar.jsonwalk import find_dicts
from radar.models import RawItem
from radar.textnorm import norm_phrase


class ShopeeCollector(Collector):
    name = "shopee"
    source = "autocomplete"
    needs_vn_ip = True

    def collect(self) -> Iterable[RawItem]:
        from radar.browser import open_page

        errors: list[str] = []
        with open_page(proxy=self.proxy, headless=self.ctx.settings.headless) as page:
            page.goto("https://shopee.vn/", wait_until="domcontentloaded", timeout=45000)
            page.wait_for_timeout(3000)
            for sv in self.ctx.unique_values("keyword", int(self.opts.get("max_keywords", 40))):
                try:
                    res = page.request.get("https://shopee.vn/api/v4/search/search_hint", params={"keyword": sv.value, "search_type": 0, "version": 1})
                    data = res.json()
                except Exception as e:  # noqa: BLE001
                    errors.append(f"{sv.value}: {e.__class__.__name__}")
                    continue
                hints = [d.get("keyword") for d in find_dicts(data, lambda x: isinstance(x.get("keyword"), str))]
                previous = set(self.ctx.store.get(f"autocomplete:shopee:{norm_phrase(sv.value)}", []))
                for pos, s in enumerate(dict.fromkeys(hints), start=1):
                    yield self.item("shopee", f"{sv.value}:{s}", {"seed": sv.value, "suggestion": s, "position": pos,
                                                                   "is_new": bool(previous) and norm_phrase(s) not in previous},
                                    title=s, metric=float(pos), industry_slug=sv.industry_slug, company_id=sv.company_id)
                self.ctx.store.put(f"autocomplete:shopee:{norm_phrase(sv.value)}", sorted(previous | {norm_phrase(h) for h in hints}))
                page.wait_for_timeout(1200)
        if errors:
            self.ctx.notes["errors"] = errors[:30]
