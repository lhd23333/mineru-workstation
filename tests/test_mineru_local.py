"""mineru_local 进度估算纯函数测试：页数解析、按档位估算、渐近进度。

还锁住「服务未运行时自动静默拉起」的行为（不依赖真实 MinerU），以及
分批解析的切批规则与拉取范围（2026-10-26 加入）。
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from app.engines import mineru_local as ml
from app.engines.mineru_local import (
    _ease,
    _estimate_parse_seconds,
    _parse_page_count,
    _PARSE_EXPECTED_S,
)


@pytest.fixture()
def client_no_sleep(monkeypatch):
    """构造 MineruLocalClient，并把轮询 sleep 打桩为 0，避免拖慢测试。"""
    monkeypatch.setattr(ml.time, "sleep", lambda _s: None)
    return ml.MineruLocalClient()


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


# ---------- 分批解析 ----------

def test_parse_page_numbers_expands_ranges():
    assert ml._parse_page_numbers("1-3,5") == [1, 2, 3, 5]


@pytest.mark.parametrize("value", [None, "", "all", "abc", "0-3", "3-1"])
def test_parse_page_numbers_unparseable(value):
    assert ml._parse_page_numbers(value) is None


def test_split_page_ranges_aligns_to_batch():
    pages = list(range(1, 131))
    assert ml._split_page_ranges(pages, 64) == [
        ("1-64", 64), ("65-128", 64), ("129-130", 2)]


def test_split_page_ranges_keeps_gaps():
    assert ml._split_page_ranges([1, 2, 3, 10, 11], 2) == [
        ("1-2", 2), ("3", 1), ("10-11", 2)]


def test_split_page_ranges_single_page():
    assert ml._split_page_ranges([7], 64) == [("7", 1)]


def test_plan_batches_uses_requested_range(client_no_sleep):
    total, batches = client_no_sleep._plan_batches(Path("x.pdf"), "1-50")
    assert total == 50
    assert batches == [("1-50", 50)]


def test_plan_batches_splits_large_requested_range(client_no_sleep):
    total, batches = client_no_sleep._plan_batches(Path("x.pdf"), "1-200")
    assert total == 200
    assert [batch for batch, _pages in batches] == [
        "1-64", "65-128", "129-192", "193-200"]


def test_plan_batches_all_queries_page_count(monkeypatch, client_no_sleep):
    monkeypatch.setattr(client_no_sleep, "_doc_page_count", lambda _p: 130)
    total, batches = client_no_sleep._plan_batches(Path("x.pdf"), "all")
    assert total == 130
    assert [batch for batch, _pages in batches] == [
        "1-64", "65-128", "129-130"]


def test_plan_batches_falls_back_when_page_count_unknown(
        monkeypatch, client_no_sleep):
    monkeypatch.setattr(client_no_sleep, "_doc_page_count", lambda _p: None)
    total, batches = client_no_sleep._plan_batches(Path("x.pdf"), "all")
    assert total is None
    assert batches == [("all", 0)]


def test_fetch_markdown_passes_page_range(client_no_sleep, monkeypatch):
    """拉取必须限定在本次解析范围，否则游标会请求未解析页段而 404。"""
    calls = []

    def fake_request(method, path, *, params=None, json=None, timeout=(5, 120)):
        calls.append(dict(params or {}))
        return {"content": "x", "next_request": {}}

    monkeypatch.setattr(client_no_sleep, "_request", fake_request)
    client_no_sleep._fetch_markdown(
        "abc", progress_cb=None, cancel_check=None, page_range="1-50")
    assert calls[0]["page_range"] == "1-50"


def test_plan_percent_is_monotonic_and_bounded():
    """分批进度必须单调：批完成点和下一批提交点都走同一映射，不能倒退。"""
    plan = {"total_pages": 130}
    values = [ml._plan_percent(plan, n) for n in range(0, 131, 5)]
    assert all(a <= b for a, b in zip(values, values[1:]))
    assert ml._plan_percent(plan, 0) == ml._P_SUBMIT
    assert ml._plan_percent(plan, 130) == ml._P_PARSE_MAX
    assert ml._plan_percent(plan, 999) == ml._P_PARSE_MAX
    assert ml._plan_percent(None, 0) == ml._P_PARSE_MAX


def test_bar_from_status_picks_latest_counter():
    """取 stderr 尾部最后一条进度条，而不是最早那条。"""
    body = {"parse_server_stderr_logs": [
        "VLM Predict:  21%|██        | 95/456 [19:06<2:35:12, 25.80s/it]",
        "VLM Predict:  23%|██▎       | 104/456 [21:31<35:58,  6.13s/it]",
    ]}
    assert ml._bar_from_status(body) == (104, 456)


def test_bar_from_status_handles_cr_updates():
    """tqdm 用 \\r 原地刷新：同一元素里挤着多次更新时要取最后一次。"""
    line = ("VLM Predict:  20%|██        | 92/456 [17:05<2:18:30]\r"
            "VLM Predict:  21%|█▉        | 96/456 [20:02<3:25:15]")
    assert ml._bar_from_status(
        {"parse_server_stderr_logs": [line]}) == (96, 456)


def test_bar_from_status_reads_ocr_bar_for_flash():
    line = "OCR-rec Predict: 100%|██████████| 753/753 [00:09<00:00, 82.57it/s]"
    assert ml._bar_from_status(
        {"parse_server_stderr_logs": [line]}) == (753, 753)


@pytest.mark.parametrize("body", [
    None, {}, {"parse_server_stderr_logs": []},
    {"parse_server_stderr_logs": ["loading models..."]},
    {"parse_server_stderr_logs": ["VLM Predict: 120%| | 500/456 [x]"]},
])
def test_bar_from_status_returns_none_without_valid_bar(body):
    assert ml._bar_from_status(body) is None


def test_page_set_to_range_merges_consecutive():
    assert ml._page_set_to_range({1, 2, 3, 5, 8, 9}) == "1-3,5,8-9"


def test_clip_cursor_range_stops_beyond_request():
    # 只解析 1-50 时，服务端仍会按整书页数把游标推到 51-60
    assert ml._clip_cursor_range("51-60", "1-50") is None


def test_clip_cursor_range_clips_overlap():
    assert ml._clip_cursor_range("41-60", "1-50") == "41-50"


def test_clip_cursor_range_keeps_range_inside_request():
    assert ml._clip_cursor_range("41-50", "1-50") == "41-50"


def test_fetch_markdown_stops_when_cursor_leaves_request(
        client_no_sleep, monkeypatch):
    """服务端游标越过请求范围时，客户端应直接收工而不是 404 重试。"""
    responses = [
        {"content": "A", "next_request": {"page_range": "11-20"}},
        {"content": "B", "next_request": {"page_range": "21-30"}},
    ]
    calls = []

    def fake_request(method, path, *, params=None, json=None, timeout=(5, 120)):
        calls.append(dict(params or {}))
        return responses[len(calls) - 1]

    monkeypatch.setattr(client_no_sleep, "_request", fake_request)
    md = client_no_sleep._fetch_markdown(
        "abc", progress_cb=None, cancel_check=None, page_range="1-20")
    assert md == "AB"
    assert len(calls) == 2       # 第二次游标 21-30 超出 1-20，不再发请求


# ---------- 服务自动拉起 ----------

def test_ensure_server_skips_start_when_ready(monkeypatch, client_no_sleep):
    calls = []
    monkeypatch.setattr(client_no_sleep, "_server_ready", lambda: True)
    monkeypatch.setattr(ml, "server_action",
                        lambda action: calls.append(action) or {"ok": True})
    client_no_sleep._ensure_server()
    assert calls == []


def test_ensure_server_auto_starts_and_waits(monkeypatch, client_no_sleep):
    calls = []
    monkeypatch.setattr(client_no_sleep, "_server_ready", lambda: False)
    monkeypatch.setattr(client_no_sleep, "_status_body", lambda: None)
    waited = []
    monkeypatch.setattr(client_no_sleep, "_wait_ready",
                        lambda progress_cb, cancel_check, deadline: waited.append(deadline))
    monkeypatch.setattr(ml, "server_action",
                        lambda action: calls.append(action) or {"ok": True})
    stages = []
    client_no_sleep._ensure_server(progress_cb=lambda p, s: stages.append((p, s)))
    assert calls == ["start"]
    assert len(waited) == 1
    assert any("启动 MinerU 服务" in s for _p, s in stages)


def test_ensure_server_reports_start_failure(monkeypatch, client_no_sleep):
    monkeypatch.setattr(client_no_sleep, "_server_ready", lambda: False)
    monkeypatch.setattr(client_no_sleep, "_status_body", lambda: None)
    monkeypatch.setattr(ml, "server_action",
                        lambda action: {"ok": False, "detail": "端口被占用"})
    with pytest.raises(ml.MineruLocalError, match="端口被占用"):
        client_no_sleep._ensure_server()


def test_wait_ready_times_out(monkeypatch, client_no_sleep):
    import time
    monkeypatch.setattr(ml, "_AUTO_START_WAIT_S", 0.0)
    monkeypatch.setattr(client_no_sleep, "_status_body", lambda: {"running": True})
    with pytest.raises(ml.MineruLocalError, match="未就绪"):
        client_no_sleep._wait_ready(None, None, deadline=time.time())


def test_wait_ready_is_cancellable(monkeypatch, client_no_sleep):
    import time
    monkeypatch.setattr(client_no_sleep, "_status_body", lambda: {"running": True})
    with pytest.raises(ml.MineruCancelled):
        client_no_sleep._wait_ready(None, lambda: True, deadline=time.time() + 30)


def test_wait_ready_reports_last_engine_error_on_timeout(monkeypatch, client_no_sleep):
    import time
    body = {"running": True, "parse_server": {"local": {
        "healthy": False, "starting": False,
        "error_code": "model_load_failed", "error_msg": "模型加载失败"}}}
    monkeypatch.setattr(client_no_sleep, "_status_body", lambda: body)
    monkeypatch.setattr(ml, "_AUTO_START_WAIT_S", 0.2)
    with pytest.raises(ml.MineruLocalError, match="模型加载失败"):
        client_no_sleep._wait_ready(None, None, deadline=time.time() + 0.2)


def test_engine_ready_requires_healthy_and_not_starting():
    assert ml._engine_ready(
        {"parse_server": {"local": {"healthy": True, "starting": False}}})
    assert not ml._engine_ready(
        {"parse_server": {"local": {"healthy": True, "starting": True}}})
    assert not ml._engine_ready(
        {"parse_server": {"local": {"healthy": False, "starting": False}}})
    assert not ml._engine_ready({"running": True})


def test_server_ready_requires_engine(monkeypatch, client_no_sleep):
    body = {"running": True,
            "parse_server": {"local": {"healthy": False, "starting": True}}}
    monkeypatch.setattr(client_no_sleep, "_status_body", lambda: body)
    assert not client_no_sleep._server_ready()
    body["parse_server"]["local"] = {"healthy": True, "starting": False}
    assert client_no_sleep._server_ready()


@pytest.mark.skipif(os.name != "nt", reason="仅 Windows 有关闭控制台参数")
def test_hidden_console_kwargs_hide_window():
    kwargs = ml._hidden_console_kwargs()
    si = kwargs["startupinfo"]
    assert si.dwFlags & subprocess.STARTF_USESHOWWINDOW
    assert si.wShowWindow == subprocess.SW_HIDE
    # 必须新建控制台（隐藏），而不是 CREATE_NO_WINDOW——否则孙进程会另建可见窗口
    assert kwargs["creationflags"] == subprocess.CREATE_NEW_CONSOLE
