"""Dòng lệnh: radar run | collect | listen | daemon | check | flush | discover

Ví dụ:
  radar check                          kiểm tra cấu hình, kết nối web và API key
  radar run                            chạy toàn bộ một lần (thu thập + xử lý + AI)
  radar run --mode collect             chỉ thu thập
  radar collect google_trends          chỉ thu thập một nguồn
  radar run --mode plans --force       lập lại kế hoạch tháng
  radar run --dry-run                  chạy thử, không gửi lên web (ghi ra data/dry-run/)
  radar daemon                         chạy nền theo lịch + nhận lệnh từ web
  radar listen                         chỉ nhận lệnh từ web (không chạy theo lịch)
  radar discover creative-center       mở trình duyệt, in các URL API mà trang gọi (khi nguồn đổi cấu trúc)
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from logging.handlers import RotatingFileHandler

from radar import __version__
from radar.collectors import REGISTRY, SOURCE_TO_COLLECTORS
from radar.settings import Settings, load_settings


def setup_logging(settings: Settings, verbose: bool) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s", "%Y-%m-%d %H:%M:%S")
    root = logging.getLogger()
    root.setLevel(level)
    console = logging.StreamHandler(sys.stdout)
    console.setFormatter(fmt)
    root.addHandler(console)
    (settings.data_dir / "logs").mkdir(parents=True, exist_ok=True)
    file = RotatingFileHandler(settings.data_dir / "logs" / "radar.log", maxBytes=5_000_000, backupCount=5, encoding="utf-8")
    file.setFormatter(fmt)
    root.addHandler(file)
    for noisy in ("httpx", "httpcore", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def cmd_check(settings: Settings) -> int:
    from radar.store import Store
    from radar.web import WebClient, WebError

    ok = True
    print(f"radar {__version__} · máy: {settings.host} · dữ liệu: {settings.db_path}")
    print(f"Web: {settings.web_url}")
    if not settings.secret:
        print("  ✗ Thiếu RADAR_SECRET")
        ok = False
    else:
        try:
            cfg = WebClient(settings.web_url, settings.secret, Store(settings.db_path)).get_config()
            print(f"  ✓ Kết nối được. {len(cfg.get('companies', []))} công ty bật Radar, {len(cfg.get('industries', []))} ngành, {len(cfg.get('sources', []))} nguồn.")
        except WebError as e:
            print(f"  ✗ {e}")
            ok = False
    print("AI (Claude):", "✓ có ANTHROPIC_API_KEY" if settings.anthropic_api_key else "✗ chưa có ANTHROPIC_API_KEY (bỏ qua chấm điểm AI, ý tưởng, kế hoạch)")
    print(f"  model nhanh {settings.model_fast} · viết {settings.model_writer} · kế hoạch {settings.model_planner} · theo lô: {settings.use_batch}")
    if not settings.prices:
        print("  ! chưa khai báo giá model (ai.prices trong config.yaml) → nhật ký AI không có chi phí")
    from radar.pipeline.embeddings import Embedder
    from radar.store import Store as _S

    print("Embedding:", Embedder(settings, _S(":memory:")).provider)
    print("YouTube:", "✓" if settings.youtube_api_key else "✗ chưa có YOUTUBE_API_KEY (bỏ qua nguồn YouTube)")
    print("Nguồn:")
    for name in REGISTRY:
        opts = settings.collector(name)
        proxy = settings.proxy_for(name)
        print(f"  {'✓' if opts.get('enabled') else '·'} {name:<16} {'bật' if opts.get('enabled') else 'tắt'}{'  qua proxy ' + str(opts.get('proxy')) if proxy else ''}")
    try:
        import playwright  # noqa: F401

        print("Playwright: ✓ (nhớ chạy `playwright install chromium` một lần)")
    except ImportError:
        print("Playwright: ✗ chưa cài")
        ok = False
    return 0 if ok else 1


def cmd_discover(settings: Settings, target: str) -> int:
    """Mở trang (có giao diện), in mọi URL JSON trang gọi — dùng khi nguồn đổi cấu trúc."""
    from radar.browser import capture_json, open_page
    from radar.collectors.ad_library import search_url
    from radar.collectors.creative_center import PAGES

    urls = {
        "creative-center": list(PAGES.values()),
        "ad-library": [search_url("VN", "trà sữa")],
        "tiktok": ["https://www.tiktok.com/tag/skincare"],
    }.get(target)
    if not urls:
        print("Chọn: creative-center | ad-library | tiktok")
        return 2
    seen = []
    with open_page(headless=False, proxy=None) as page:
        cap = capture_json(page, lambda u: any(x in u for x in ("api", "graphql")))
        for url in urls:
            print(f"→ {url}")
            page.goto(url, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(8000)
        for c in cap:
            keys = list(c.data[0].keys())[:8] if c.data and isinstance(c.data[0], dict) else []
            seen.append({"url": c.url[:300], "status": c.status, "keys": keys})
    out = settings.data_dir / f"discover-{target}.json"
    out.write_text(json.dumps(seen, ensure_ascii=False, indent=2), encoding="utf-8")
    for s in seen:
        print(f"  [{s['status']}] {s['url']}  {s['keys']}")
    print(f"Đã lưu {out}. Gửi file này cho dev nếu cần sửa collector.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="radar", description="Thu thập trend và gợi ý nội dung cho lct-marketing")
    parser.add_argument("--env", default=".env", help="file .env (mặc định .env)")
    parser.add_argument("--config", default="config.yaml", help="file cấu hình nguồn (mặc định config.yaml)")
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    p_run = sub.add_parser("run", help="chạy một lần")
    p_run.add_argument("--mode", choices=["all", "collect", "pipeline", "plans"], default="all")
    p_run.add_argument("--collector", help="chỉ một nguồn: " + ", ".join(sorted(set(REGISTRY) | set(SOURCE_TO_COLLECTORS))))
    p_run.add_argument("--force", action="store_true", help="lập lại kế hoạch tháng kể cả khi đã có")
    p_run.add_argument("--dry-run", action="store_true", help="không gửi lên web, ghi JSON ra data/dry-run/")

    p_col = sub.add_parser("collect", help="chỉ thu thập một nguồn")
    p_col.add_argument("collector")
    p_col.add_argument("--dry-run", action="store_true")

    sub.add_parser("listen", help="chỉ nhận lệnh từ web")
    sub.add_parser("daemon", help="chạy theo lịch + nhận lệnh từ web")
    sub.add_parser("check", help="kiểm tra cấu hình")
    sub.add_parser("flush", help="gửi nốt dữ liệu còn tồn lên web")
    p_disc = sub.add_parser("discover", help="xem các API mà trang nguồn gọi")
    p_disc.add_argument("target", choices=["creative-center", "ad-library", "tiktok"])

    args = parser.parse_args(argv)
    settings = load_settings(args.env, args.config)
    if getattr(args, "dry_run", False):
        settings.dry_run = True
    setup_logging(settings, args.verbose)

    if args.command == "check":
        return cmd_check(settings)
    if args.command == "discover":
        return cmd_discover(settings, args.target)

    from radar.runner import Runner

    runner = Runner(settings)
    if args.command == "run":
        result = runner.run(mode=args.mode, collector=args.collector, force=args.force, trigger="manual")
        return 0 if result.get("status") in ("success", "partial") else 1
    if args.command == "collect":
        result = runner.run(mode="collect", collector=args.collector, trigger="manual")
        return 0 if result.get("status") in ("success", "partial") else 1
    if args.command == "flush":
        sent, failed = runner.web.flush()
        print(f"Đã gửi {sent}, còn lỗi {failed}")
        return 0 if not failed else 1

    from radar.daemon import serve

    try:
        serve(runner, scheduled=args.command == "daemon")
    except KeyboardInterrupt:
        print("Đã dừng.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
