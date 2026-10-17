"""mineru_local 进度估算纯函数测试：页数解析、按档位估算、渐近进度。

这些函数只影响进度条观感，不影响解析正确性；但一旦写错会让长任务
更早"看起来卡死"，所以单独锁住行为边界。
"""
from __future__ import annotations

import pytest

from app.engines.mineru_local import (
    _ease,
    _estimate_parse_seconds,
    _parse_page_count,
    _PARSE_EXPECTED_S,
)


def test_parse_page_count_range():
    assert _parse_page_count("1-919") == 919


def test_parse_page_count_multi_segment():
    # 1-10 共 10 页 + 20-30 共 11 页
    assert _parse_page_count("1-10,20-30") == 21


def test_parse_page_count_single_page():
    assert _parse_page_count("5") == 1


@pytest.mark.parametrize("value", [None, "", "all", "-", "abc", "0-0"])
def test_parse_page_count_unparseable(value):
    assert _parse_page_count(value) is None


def test_estimate_standard_scales_with_pages():
    # 2026-10-17 实测：919 页 ≈ 15 窗口 × 186s ≈ 2790s
    assert _estimate_parse_seconds(919, "standard") == pytest.approx(30 + 3.0 * 919)


def test_estimate_flash_is_cheaper_than_standard():
    assert _estimate_parse_seconds(10, "flash") < _estimate_parse_seconds(10, "standard")


def test_estimate_unknown_pages_falls_back():
    assert _estimate_parse_seconds(None, "standard") == _PARSE_EXPECTED_S
    assert _estimate_parse_seconds(0, "standard") == _PARSE_EXPECTED_S


def test_ease_starts_at_lo():
    assert _ease(0, 240, 10, 78) == 10


def test_ease_reaches_hi_at_expected_without_creep():
    assert _ease(240, 240, 10, 78) == 78


def test_ease_never_exceeds_hi():
    assert _ease(10_000, 240, 10, 78) == 78


def test_ease_creep_reserves_headroom_and_does_not_regress():
    # 到达预期时留 2 个百分点，之后仍有可见推进
    at_expected = _ease(240, 240, 10, 78, creep=True)
    later = _ease(360, 240, 10, 78, creep=True)
    assert at_expected == 76
    assert later == 77
    # 再久也不越过 hi-1，且相对前一刻不倒退
    assert _ease(2400, 240, 10, 78, creep=True) == 77
    assert at_expected < later


def test_ease_creep_is_monotonic():
    values = [_ease(t, 240, 10, 78, creep=True) for t in range(0, 3600, 60)]
    assert all(a <= b for a, b in zip(values, values[1:]))
