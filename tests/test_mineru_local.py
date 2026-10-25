"""mineru_local 进度估算纯函数测试：页数解析、按档位估算、渐近进度。

还锁住「服务未运行时自动静默拉起」的行为（不依赖真实 MinerU）。
"""
from __future__ import annotations

import os
import subprocess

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
