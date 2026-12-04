"""Prompt và JSON schema cho các bước AI. Cùng tinh thần với App\\Modules\\Radar\\Support\\Prompts bên web,
để kết quả trên trang Thử nghiệm giống kết quả chạy hằng ngày."""

from __future__ import annotations

import json
from typing import Any

SYSTEM = (
    "Bạn là chuyên gia marketing nội dung cho doanh nghiệp vừa và nhỏ tại Việt Nam. "
    "Bạn hiểu TikTok, Facebook, YouTube và hành vi tìm kiếm của người Việt. "
    "Bạn đánh giá thẳng thắn: trend không hợp thì nói không hợp. "
    'Không đề xuất nội dung vi phạm Luật Quảng cáo Việt Nam (không tuyệt đối hoá như "tốt nhất", "số 1"; '
    "không nói công dụng chữa bệnh với thực phẩm, mỹ phẩm), không sao chép nội dung của người khác. "
    "Luôn viết tiếng Việt có dấu."
)


def _j(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2, default=str)


def profile_block(company: dict, industry: dict | None) -> str:
    profile = {"cong_ty": company.get("name"), "website": company.get("website"), **(company.get("profile") or {})}
    if company.get("brand_keywords"):
        profile["tu_khoa_thuong_hieu"] = company["brand_keywords"]
    if industry:
        profile["mo_ta_nganh"] = industry.get("description")
        if industry.get("banned_terms"):
            profile["tu_cam_cua_nganh"] = industry["banned_terms"]
        if industry.get("content_formats"):
            profile["dinh_dang_hop_nganh"] = industry["content_formats"]
    profile = {k: v for k, v in profile.items() if v not in (None, "", [], {})}
    return f"<ho_so_doanh_nghiep>\n{_j(profile)}\n</ho_so_doanh_nghiep>"


def trend_line(t: Any, ref: str) -> dict:
    return {k: v for k, v in {
        "ma": ref,
        "ten": t.label,
        "loai": t.kind,
        "chu_de": t.topic,
        "giai_doan": t.stage,
        "toc_do_tang": round(t.velocity, 2) if t.velocity is not None else None,
        "nguon": t.sources,
        "han_dang": t.post_before,
        "tu_khoa_goc": t.meta.get("seed"),
        "khan_gia": t.meta.get("audience"),
        "tin_hieu": t.meta.get("signals"),
    }.items() if v not in (None, [], {})}


def feedback_block(company: dict) -> str:
    fb = company.get("feedback") or []
    if not fb:
        return ""
    used = [f["trend_key"] for f in fb if f["status"] == "used"][:15]
    skipped = [f["trend_key"] for f in fb if f["status"] in ("skipped", "irrelevant")][:15]
    return f"\n<phan_hoi_truoc>\nĐã dùng: {used}\nĐã bỏ qua / không liên quan: {skipped}\n</phan_hoi_truoc>"


def score_prompt(company: dict, industry: dict | None, trends: list[tuple[str, Any]]) -> str:
    lines = [trend_line(t, ref) for ref, t in trends]
    return (
        f"{profile_block(company, industry)}{feedback_block(company)}\n\n<trend>\n{_j(lines)}\n</trend>\n\n"
        "Chấm từng trend cho doanh nghiệp trên:\n"
        "- relevance (0-10): liên quan tự nhiên tới sản phẩm và khách hàng mục tiêu\n"
        "- fit (0-10): hợp giọng thương hiệu và khả năng sản xuất nội dung\n"
        "- risk: rủi ro nếu có (vi phạm luật quảng cáo, nhạy cảm, lệch thương hiệu), để trống nếu không\n"
        "- reason: một câu ngắn giải thích\n"
        "Trend không liên quan thì cho điểm thấp, đừng cố gán ghép. Tham khảo phản hồi trước của doanh nghiệp nếu có."
    )


SCORE_SCHEMA = {
    "type": "object",
    "properties": {
        "scores": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "ma": {"type": "string"},
                    "relevance": {"type": "number"},
                    "fit": {"type": "number"},
                    "risk": {"type": "string"},
                    "reason": {"type": "string"},
                },
                "required": ["ma", "relevance", "fit", "reason"],
            },
        }
    },
    "required": ["scores"],
}


def ideas_prompt(company: dict, industry: dict | None, trends: list[tuple[str, Any]], per_trend: int) -> str:
    lines = [trend_line(t, ref) for ref, t in trends]
    return (
        f"{profile_block(company, industry)}\n\n<trend>\n{_j(lines)}\n</trend>\n\n"
        f"Với MỖI trend trên, đề xuất {per_trend} góc triển khai nội dung riêng cho doanh nghiệp này. Mỗi ý tưởng gồm:\n"
        "- ma: mã trend\n- title: tên ý tưởng\n- format: ví dụ video 15 giây, carousel, livestream\n"
        "- channel: TikTok / Facebook / Instagram / YouTube\n- hook: câu mở đầu cho 3 giây đầu\n"
        "- script: kịch bản ngắn theo cảnh, quay được bằng điện thoại trong ngày\n- caption\n"
        "- hashtags: 5-8 hashtag, có hashtag ngách tiếng Việt\n"
        "Ưu tiên ý tưởng dễ làm với năng lực sản xuất đã nêu, kịp đăng trước hạn của trend."
    )


IDEAS_SCHEMA = {
    "type": "object",
    "properties": {
        "ideas": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "ma": {"type": "string"},
                    "title": {"type": "string"},
                    "format": {"type": "string"},
                    "channel": {"type": "string"},
                    "hook": {"type": "string"},
                    "script": {"type": "string"},
                    "caption": {"type": "string"},
                    "hashtags": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["ma", "title", "format", "channel", "hook", "script", "caption", "hashtags"],
            },
        }
    },
    "required": ["ideas"],
}


def plan_prompt(company: dict, industry: dict | None, month_label: str, month_start: str, month_end: str,
                events: list[dict], long_trends: list[tuple[str, Any]], posts_per_week: int) -> str:
    return (
        f"{profile_block(company, industry)}{feedback_block(company)}\n\n"
        f"<thang>{month_label} (từ {month_start} đến {month_end})</thang>\n"
        f"<su_kien_mua_vu>\n{_j(events)}\n</su_kien_mua_vu>\n"
        f"<xu_huong_dai_han_va_nhu_cau_tim_kiem>\n{_j([trend_line(t, ref) for ref, t in long_trends])}\n</xu_huong_dai_han_va_nhu_cau_tim_kiem>\n\n"
        f"Lập kế hoạch nội dung cho tháng trên, khoảng {posts_per_week} bài mỗi tuần:\n"
        "- summary: định hướng chính của tháng (3-5 câu)\n"
        "- pillars: 3-5 trụ cột nội dung, mỗi trụ cột có name, share (% số bài, tổng 100), description\n"
        "- items: từng bài theo ngày (date dạng YYYY-MM-DD, nằm trong tháng), channel, pillar, title, "
        "type = 'fixed' (khung cố định: mùa vụ, trụ cột, nhu cầu tìm kiếm) hoặc 'trend_slot' (ô trống để điền trend nóng trong tháng), notes\n"
        "Khoảng 70-80% là 'fixed', 20-30% là 'trend_slot' rải đều các tuần. "
        "Chuẩn bị nội dung mùa vụ trước sự kiện theo số ngày chuẩn bị đã nêu. Chỉ dùng kênh doanh nghiệp đang có nếu đã nêu."
    )


PLAN_SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "pillars": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"name": {"type": "string"}, "share": {"type": "number"}, "description": {"type": "string"}},
                "required": ["name", "share"],
            },
        },
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "date": {"type": "string"},
                    "channel": {"type": "string"},
                    "pillar": {"type": "string"},
                    "title": {"type": "string"},
                    "type": {"type": "string", "enum": ["fixed", "trend_slot"]},
                    "notes": {"type": "string"},
                },
                "required": ["date", "channel", "title", "type"],
            },
        },
    },
    "required": ["summary", "pillars", "items"],
}
