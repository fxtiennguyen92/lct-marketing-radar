"""Chạy nền: theo lịch (settings.schedule, giờ Việt Nam) + lắng nghe lệnh từ web mỗi `listen_interval` giây.

Máy tắt lúc tới giờ chạy thì khi bật lại sẽ chạy bù MỘT lần cho các mốc đã lỡ trong ngày.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from radar.runner import Runner
from radar.web import WebError

log = logging.getLogger("radar.daemon")


def due_slots(now: datetime, schedule: list[str], done: set[str]) -> list[str]:
    today = now.date().isoformat()
    out = []
    for hhmm in schedule:
        h, m = (int(x) for x in hhmm.split(":"))
        slot = f"{today} {h:02d}:{m:02d}"
        if (now.hour, now.minute) >= (h, m) and slot not in done:
            out.append(slot)
    return out


def handle_command(runner: Runner, command: dict) -> tuple[str, dict]:
    params = command.get("params") or {}
    kind = command.get("type")
    mode = {"run_all": "all", "collect": "collect", "pipeline": "pipeline", "plans": "plans"}.get(kind)
    if not mode:
        return "failed", {"error": f"Lệnh không hỗ trợ: {kind}"}
    result = runner.run(mode=mode, collector=params.get("collector"), force=bool(params.get("force")), trigger="command")
    return ("done" if result.get("status") in ("success", "partial") else "failed"), {
        "status": result.get("status"), "run_uuid": result.get("run_uuid"), "summary": result.get("summary"), "error": result.get("error"),
    }


def serve(runner: Runner, *, scheduled: bool = True, once: bool = False) -> None:
    settings = runner.settings
    tz = ZoneInfo(settings.timezone)
    log.info("Radar chạy nền: lịch %s, hỏi lệnh mỗi %ss%s", settings.schedule if scheduled else "tắt", settings.listen_interval,
             "" if not once else " (một vòng)")
    while True:
        now = datetime.now(tz)
        if scheduled:
            done = set(runner.store.get("schedule_done", []))
            slots = due_slots(now, settings.schedule, done)
            if slots:
                log.info("Tới lịch %s", ", ".join(slots))
                runner.run(mode="all", trigger="schedule")
                done |= set(slots)
                runner.store.put("schedule_done", sorted(done)[-60:])

        try:
            command = runner.web.next_command()
        except WebError as e:
            log.warning("Không hỏi được lệnh từ web: %s", e)
            command = None
        if command:
            log.info("Nhận lệnh #%s: %s %s", command["id"], command["type"], command.get("params"))
            try:
                status, result = handle_command(runner, command)
            except Exception as e:  # noqa: BLE001
                log.exception("Lệnh #%s lỗi", command["id"])
                status, result = "failed", {"error": str(e)}
            try:
                runner.web.finish_command(command["id"], status, result)
            except WebError as e:
                log.warning("Không báo được kết quả lệnh: %s", e)
            continue  # có lệnh thì hỏi tiếp ngay

        try:
            runner.web.flush()  # gửi nốt dữ liệu còn tồn (nếu lần trước mất mạng)
        except WebError:
            pass
        if once:
            return
        time.sleep(settings.listen_interval)
