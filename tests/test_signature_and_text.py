from datetime import date, datetime, timedelta

from radar.jsonwalk import find_dicts, parse_json_lenient
from radar.pipeline import velocity
from radar.textnorm import contains_term, norm_key, norm_phrase
from radar.web import sign


def test_signature_matches_shared_vector():
    # Cùng bộ giá trị với tests/Feature/Radar/RadarApiTest.php của lct-marketing
    assert sign("radar-test-secret", "1700000000", "POST", "/raw-items", '{"a":1}') == "24eb00e529652b6edc556a4e00521904141604bf843bb98ee6905f3e421e1e57"


def test_vietnamese_normalisation_merges_variants():
    assert norm_key("#Dưỡng Da") == norm_key("duongda") == "duongda"
    assert norm_key("Đà Nẵng") == "danang"
    assert norm_phrase("Kem  Chống Nắng!") == "kem chong nang"
    assert contains_term("Review kem chống nắng cho da dầu", "kem chong nang")
    assert not contains_term("bánh kem bắp", "kem chống nắng")


def test_json_helpers():
    assert parse_json_lenient(")]}',\n{\"a\": 1}") == [{"a": 1}]
    assert parse_json_lenient('for (;;);{"a":1}\n{"b":2}') == [{"a": 1}, {"b": 2}]
    data = {"x": [{"ad_archive_id": "1", "snapshot": {}}, {"y": {"ad_archive_id": "2", "page_name": "P"}}]}
    assert [d["ad_archive_id"] for d in find_dicts(data, lambda d: "ad_archive_id" in d)] == ["1", "2"]


def test_velocity_stages():
    today = date(2026, 12, 4)
    old = datetime(2026, 10, 1)
    days = [(today - timedelta(days=i)).isoformat() for i in range(10, 0, -1)]

    rising = dict(zip(days, [10, 10, 11, 10, 12, 12, 13, 20, 26, 30]))
    v, stage, post = velocity.compute(rising, old, today)
    assert v > 0.5 and stage == "rising" and post == "2026-12-09"

    new = velocity.compute(rising, datetime(2026, 12, 1), today)
    assert new[1] == "emerging" and new[2] == "2026-12-11"

    falling = dict(zip(days, [30, 30, 29, 28, 25, 20, 15, 10, 8, 6]))
    assert velocity.compute(falling, old, today)[1] == "declining"
    assert velocity.compute(falling, old, today)[2] is None

    turning = dict(zip(days, [10, 10, 10, 10, 10, 10, 30, 40, 45, 38]))
    assert velocity.compute(turning, old, today)[1] == "peak"

    flat = dict(zip(days, [10] * 10))
    assert velocity.compute(flat, old, today)[1] == "stable"

    assert velocity.from_rise_percent(5000, datetime(2026, 12, 3), today)[1] == "emerging"
