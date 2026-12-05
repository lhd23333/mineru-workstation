"""本地 MinerU（doclib HTTP API）客户端。

移植并简化自配套 QuizForge 项目的 ``mineru_local.py``（同作者，已实战验证），
保留全部踩坑修复，剥离试题加工特化逻辑（页眉页脚剔除、content_list 生成等）。

流程：
    1. POST /parses                提交解析（doclib 按文件哈希缓存，命中即复用）
    2. GET  /parses?doc_ref=<sha>  轮询直到 done / superseded
    3. GET  /docs/{sha}/content    游标分页拉 Markdown（next_request 驱动）
    4. GET  /content?locator=...   图片定位符导出 PNG 到 images/，正文改相对引用

保留的实战细节（来自原版注释，均有实测依据）：
- GET /parses 会忽略 ids 参数，必须 doc_ref 过滤 + 本地按 id 核对，否则窗口
  「恰好全是 done」会被误判为完成，拉内容时 404 not_cached
- 分页完成条件以 next_request 为准（服务端还有后续页段时也会返回 truncated=False）
- 图片引用替换必须整词匹配（str.replace 会把 block:1 前缀命中 block:13）
- 本地回环必须 trust_env=False（Clash 等系统代理劫持 127.0.0.1 会莫名失败）
- POST /parses 必须显式 page_range（省略时 doclib 默认只解析前 10 页）
- 模块级锁串行化（8GB 显存单租户，一次只跑一个解析）

相对原版的新增：进度回调 ``progress_cb(percent, stage)`` 与取消检查
``cancel_check() -> bool``（任务面板需要）；服务启停封装 ``server_action()``。
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

import requests

from .. import config
from ..models import PROGRESS_CAP

_CONTENT_LIMIT = 30000  # 单次 content 拉取字符上限；分页由 next_request 驱动
_MAX_CONTENT_PAGES = 300  # 兜底页数上限（正常文档几十次分页内结束）

# 面板进度制：提交 10 -> 解析 78 -> 正文 84 -> 图片 88(=CAP)；done 由编排层置 100
_P_SUBMIT = 10
_P_PARSE_MAX = 78
_P_CONTENT_MAX = 84
_P_IMAGES_MAX = PROGRESS_CAP

# 图片定位符：doc:<short_id>/tier:<tier>/page:<n>[/<kind>:<n>]
_LOCATOR_RE = re.compile(
    r"doc:[0-9a-fA-F]{6,}/tier:[^/)\s]+/page:\d+(?:/[A-Za-z_]+:\d+)?")
_LOCATOR_PARTS_RE = re.compile(
    r"doc:[0-9a-fA-F]+/tier:[^/]+/page:(?P<page>\d+)"
    r"(?:/[A-Za-z_]+:(?P<block>\d+))?")
_MIME_EXT = {"image/png": ".png", "image/jpeg": ".jpg",
             "image/webp": ".webp", "image/gif": ".gif"}

_PARSE_LOCK = threading.Lock()

# 自动拉起 MinerU 后等待「doclib + 解析引擎」就绪的上限（秒）。
# mineru server start 自身最多等 30s（SERVER_START_TIMEOUT_SEC）只到 doclib
# 可响应；它管理的 parse-server（standard 档 --preload-models）实测还要
# ≈40s 才能 healthy，且冷启动失败时 doclib 会自动重启（最多 3 次），
# 故留出一次重启 + 预加载的余量。
_AUTO_START_WAIT_S = 180.0

logger = logging.getLogger(__name__)

# 解析阶段的"预期时长"（秒）：用于把等待时间映射成渐近进度条。
# standard 实测（2026-10-17，919 页 / 15 个 64 页窗口 / 每窗口 ≈186s）：≈3.0s/页；
# flash 实测 10 页推理 8~11s，加准备开销取 0.8s/页；advanced 无实测，按
# standard × 1.6 保守估计 [推测]。只影响进度条观感，不影响正确性。
_PARSE_EXPECTED_S = 240.0  # 页数未知时的兜底（≈ 中位数文档）
_TIER_S_PER_PAGE = {"flash": 0.8, "standard": 3.0, "advanced": 4.8}
_TIER_BASE_S = {"flash": 15.0, "standard": 30.0, "advanced": 45.0}

# 分批解析：parse-server 内部本就按 64 页窗口处理（日志实测
# "window_size=64"），但 doclib 只在**整批**跑完时写一次 JSON。500+ 页整本
# 提交时，中途任何中断（引擎重启 / 客户端超时）都会让已跑完的窗口作废——
# 2026-10-25 的 511 页《数据结构》即因此白跑一小时。客户端按同一窗口大小
# 切批，让每批独立落盘；重提时 doclib 会自动跳过已完成页段（parse_svc
# request_parse step 1），断点续传由此成立。
_BATCH_PAGES = 64              # 与服务端 window_size 对齐
_BATCH_TIMEOUT_MIN = 600.0     # 单批最少等待（秒）
_BATCH_TIMEOUT_PER_PAGE = 45.0  # 单批每页余量：扫描书实测 7~21s/页


class MineruLocalError(RuntimeError):
    """本地 MinerU 服务或解析错误。消息面向用户，可直接进任务错误栏。"""


class MineruCancelled(RuntimeError):
    """用户取消了任务。"""


def _report(progress_cb, percent: int, stage: str) -> None:
    if progress_cb is not None:
        progress_cb(max(0, min(100, int(percent))), stage)


def _check_cancel(cancel_check) -> None:
    if cancel_check is not None and cancel_check():
        raise MineruCancelled("任务已取消")


def _ease(elapsed: float, expected: float, lo: int, hi: int, *,
          creep: bool = False) -> int:
    """已用时间 -> [lo, hi] 的渐近进度：先快后慢，永不越界。

    creep=True 时（解析等待阶段），渐近目标留 2 个百分点给超期段：超过
    expected 后每 2 分钟再 +1%，封顶 hi-1。长任务（如 919 页全本解析）
    不会在估算上限处彻底冻结，用户能区分"慢"与"死"。
    """
    ratio = min(1.0, max(0.0, elapsed) / max(1.0, expected))
    target = hi - 2 if creep else hi
    value = lo + (target - lo) * (1.0 - (1.0 - ratio) ** 2)
    if creep and elapsed > expected:
        value = min(hi - 1, target + (elapsed - expected) / 120.0)
    return max(lo, min(hi, int(value)))


def _parse_page_count(page_range) -> int | None:
    """从 doclib 的 page_range（如 "1-919"、"1-10,20-30"）解析页数。

    无法解析（如 "all"）时返回 None，由调用方回退到默认预期。
    """
    if not page_range:
        return None
    total = 0
    for part in str(page_range).split(","):
        part = part.strip()
        match = re.fullmatch(r"(\d+)\s*-\s*(\d+)", part)
        if match:
            lo, hi = int(match.group(1)), int(match.group(2))
            if lo >= 1 and hi >= lo:
                total += hi - lo + 1
            continue
        if part.isdigit():
            total += 1
            continue
        return None
    return total or None


def _parse_page_numbers(page_range) -> list[int] | None:
    """把 "1-5,8,20-30" 展开成页号列表；"all"/无法解析时返回 None。"""
    if not page_range:
        return None
    text = str(page_range).strip().lower()
    if text in ("", "all", "r"):
        return None
    pages: list[int] = []
    for part in text.split(","):
        part = part.strip()
        match = re.fullmatch(r"(\d+)\s*-\s*(\d+)", part)
        if match:
            lo, hi = int(match.group(1)), int(match.group(2))
            if lo < 1 or hi < lo:
                return None
            pages.extend(range(lo, hi + 1))
            continue
        if part.isdigit():
            number = int(part)
            if number < 1:
                return None
            pages.append(number)
            continue
        return None
    return pages or None


def _split_page_ranges(pages: list[int],
                       batch_pages: int) -> list[tuple[str, int]]:
    """页号列表 → [(页码范围, 页数)]：连续段内按 batch_pages 切。

    例：1..130 → [("1-64", 64), ("65-128", 64), ("129-130", 2)]
    """
    ordered = sorted(dict.fromkeys(pages))
    batches: list[tuple[str, int]] = []
    index = 0
    total = len(ordered)
    while index < total:
        end = index
        while end + 1 < total and ordered[end + 1] == ordered[end] + 1:
            end += 1
        lo = ordered[index]
        while lo <= ordered[end]:
            hi = min(ordered[end], lo + batch_pages - 1)
            batches.append((f"{lo}-{hi}" if hi > lo else str(lo), hi - lo + 1))
            lo = hi + 1
        index = end + 1
    return batches


def _page_set_to_range(pages) -> str:
    """页号集合 → "1-5,8" 形式（连续段合并），供 content 游标使用。"""
    ordered = sorted(set(pages))
    if not ordered:
        return ""
    parts: list[str] = []
    start = prev = ordered[0]
    for number in ordered[1:]:
        if number == prev + 1:
            prev = number
            continue
        parts.append(f"{start}-{prev}" if prev > start else str(start))
        start = prev = number
    parts.append(f"{start}-{prev}" if prev > start else str(start))
    return ",".join(parts)


def _plan_percent(plan: dict | None, pages_done: int) -> int:
    """分批模式下把「已完成页数」映射到 [_P_SUBMIT, _P_PARSE_MAX]。

    单批（plan=None）返回 _P_PARSE_MAX，保持旧语义。所有分批进度都必须
    走这里，否则批内固定报 78%、下一批提交又跳回 10%，进度条会来回跳。
    """
    if not plan:
        return _P_PARSE_MAX
    total = max(1, int(plan.get("total_pages") or 0))
    ratio = min(1.0, max(0.0, pages_done / total))
    return _P_SUBMIT + int((_P_PARSE_MAX - _P_SUBMIT) * ratio)


# parse-server 的 tqdm 进度条，standard 为 VLM Predict，flash 为 OCR-rec；
# 形如：``VLM Predict:  23%|██▎       | 104/456 [21:31<35:58, 6.13s/it]``
_BAR_RE = re.compile(r"(\d+)%\|[^|]*\|\s*(\d+)/(\d+)")
_BAR_PROBE_S = 5.0  # 探 /server/status 的间隔（秒）


def _bar_from_status(body: dict | None) -> tuple[int, int] | None:
    """从 ``/server/status`` 的 parse-server stderr 尾部取当前进度条计数。

    doclib 的解析记录只有整批的 done/parsing，没有批内进度；唯一真实的
    细粒度信号是 parse-server 写到 stderr 的 tqdm 计数。doclib 已把该日志
    尾部透出在 ``parse_server_stderr_logs`` 里，这里取最后一条带计数的条。
    tqdm 用 ``\\r`` 原地刷新，同一"行"里可能挤着多次更新，先拆开再取最后。
    取不到（纯文本 PDF 无进度条、缓存命中等）返回 None，调用方退回耗时估算。
    """
    lines = (body or {}).get("parse_server_stderr_logs") or []
    for line in reversed(lines):
        if not isinstance(line, str):
            continue
        for part in reversed(line.replace("\r", "\n").split("\n")):
            match = _BAR_RE.search(part)
            if not match:
                continue
            done, total = int(match.group(2)), int(match.group(3))
            if 0 <= done <= total and total > 0:
                return done, total
    return None


def _clip_cursor_range(next_range: str, allowed_range: str) -> str | None:
    """把服务端给出的下一段页码范围裁到请求范围内；无交集返回 None。

    doclib 的 content 游标在「本段未截断」时会完全忽略请求的 page_range，
    按**整书页数**继续往后推（server.py `_next_content_request` 非 truncated
    分支）。只解析前 N 页时，游标会越过 N 去请求未解析页段，得到
    not_cached——2026-10-11 诊断、2026-10-26 复现的部分缓存缺陷。客户端
    必须自己把游标夹回请求范围。
    """
    allowed = set(_parse_page_numbers(allowed_range) or [])
    wanted = set(_parse_page_numbers(next_range) or [])
    if not allowed or not wanted:
        return next_range
    clipped = wanted & allowed
    if not clipped:
        return None
    return _page_set_to_range(clipped) if clipped != wanted else next_range


def _estimate_parse_seconds(pages: int | None, tier: str) -> float:
    """按页数与档位估算解析耗时（秒）；页数未知时用兜底值。"""
    if not pages or pages <= 0:
        return _PARSE_EXPECTED_S
    tier = (tier or "standard").strip().lower()
    per_page = _TIER_S_PER_PAGE.get(tier, _TIER_S_PER_PAGE["standard"])
    base = _TIER_BASE_S.get(tier, _TIER_BASE_S["standard"])
    return base + per_page * pages


def _engine_ready(body: dict) -> bool:
    """doclib 状态体中 parse-server 是否可接解析（healthy 且不在启动中）。

    ``running`` 只代表 doclib 自身在监听；刚启动时它管理的 parse-server
    仍在加载模型（实测 standard 档 ≈40s），此时提交会得到
    ``engine_unavailable``（本次用户报障根因）。
    """
    local = ((body.get("parse_server") or {}).get("local") or {})
    return bool(local.get("healthy")) and not bool(local.get("starting"))


def probe_server(base_url: str | None = None, timeout: float = 1.5) -> dict:
    """探测本地 MinerU 服务可用性——不抛异常，供状态条与提交前检查。

    返回 ``{"available", "running", "engine_ready", "version", "error"}``。
    ``available`` 仍表示 doclib 可连接；``engine_ready`` 才代表能立即解析。
    服务未启动时一般毫秒级返回（连接被拒），最坏在 timeout 秒内返回。
    """
    url = (base_url or config.MINERU_BASE_URL).rstrip("/")
    try:
        with MineruLocalClient._session() as session:
            resp = session.get(f"{url}/server/status", timeout=(1.0, timeout))
        body = resp.json() if resp.status_code == 200 else {}
    except (ValueError, OSError, requests.RequestException) as exc:
        return {"available": False, "running": False, "engine_ready": False,
                "version": "", "error": f"本地 MinerU 服务未响应（{type(exc).__name__}）"}
    if not bool(body.get("running")):
        return {"available": False, "running": False, "engine_ready": False,
                "version": "", "error": "本地 MinerU 服务未在运行"}
    ready = _engine_ready(body)
    return {"available": True, "running": True, "engine_ready": ready,
            "version": str(body.get("version") or ""),
            "error": "" if ready else "解析引擎启动中…"}


def _hidden_console_kwargs() -> dict:
    """Windows 下给 mineru.exe 一个「隐藏的控制台」。

    ``mineru server start`` 内部会再 Popen ``python -m mineru.doclib.app``，
    且未传 CREATE_NO_WINDOW。若父进程完全没有控制台，Windows 会给这个孙进程
    新建一个**可见**控制台窗口（用户看到黑窗弹出）。给 mineru.exe 一个隐藏
    控制台后，孙进程继承同一窗口，全程无弹窗——CREATE_NO_WINDOW 做不到这点。
    """
    if os.name != "nt":
        return {}
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    si.wShowWindow = subprocess.SW_HIDE
    return {"startupinfo": si, "creationflags": subprocess.CREATE_NEW_CONSOLE}


def server_action(action: str, timeout: float = 120.0) -> dict:
    """对本地 MinerU 服务执行 start/stop/restart（子进程调用 mineru.exe）。

    已是目标状态时不重复操作（start 前先探测）。返回
    ``{"ok": bool, "action": str, "detail": str}``；不抛异常。
    """
    if action not in ("start", "stop", "restart"):
        return {"ok": False, "action": action, "detail": f"未知操作: {action}"}
    exe = config.mineru_exe()
    if not exe:
        return {"ok": False, "action": action,
                "detail": "未找到 mineru 可执行文件；请设置环境变量 WORKSTATION_MINERU_EXE"}
    available = probe_server().get("available")
    if action == "start" and available:
        return {"ok": True, "action": action, "detail": "服务已在运行"}
    if action == "stop" and not available:
        return {"ok": True, "action": action, "detail": "服务本就未运行"}
    kwargs = _hidden_console_kwargs()
    try:
        proc = subprocess.run(
            [exe, "server", action], capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout, **kwargs)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"ok": False, "action": action, "detail": f"执行失败: {exc}"}
    ok = proc.returncode == 0
    detail = (proc.stdout or "").strip() or (proc.stderr or "").strip()
    if not ok and not detail:
        detail = f"退出码 {proc.returncode}"
    return {"ok": ok, "action": action, "detail": detail[:500]}


class MineruLocalClient:
    """把本地 doclib 协议包装成项目统一形状的客户端（单文件解析）。"""

    def __init__(self, tier: str | None = None, base_url: str | None = None):
        self.tier = (tier or config.MINERU_DEFAULT_TIER).strip().lower()
        self.base_url = (base_url or config.MINERU_BASE_URL).rstrip("/")

    # ---------- 对外主入口 ----------

    def parse_to_dir(
        self,
        pdf_path,
        job_dir,
        *,
        page_range: str = "all",
        progress_cb=None,
        cancel_check=None,
        poll_timeout: float = 3600.0,
        poll_interval: float = 2.0,
    ) -> dict:
        """解析文件，产物写入 job_dir：``result.md`` + ``result.json``（结构化 JSON，若有）+ ``images/`` + ``meta.json``。

        progress_cb(percent, stage) 报告进度（0..PROGRESS_CAP，done 由调用方置 100）；
        cancel_check() 返回 True 时抛 MineruCancelled。返回 meta dict。
        """
        pdf_path = Path(pdf_path)
        if not pdf_path.is_file():
            raise MineruLocalError(f"文件不存在: {pdf_path}")
        job_dir = Path(job_dir)
        job_dir.mkdir(parents=True, exist_ok=True)
        started = time.time()

        _report(progress_cb, 2, "检查服务状态")
        with _PARSE_LOCK:
            self._ensure_server(progress_cb, cancel_check)
            total_pages, batches = self._plan_batches(
                pdf_path, page_range or "all", progress_cb, cancel_check)
            multi = len(batches) > 1
            sha = ""
            done_pages = 0
            for index, (batch_range, batch_pages) in enumerate(batches, start=1):
                _check_cancel(cancel_check)
                if multi:
                    # 单批超时按本批页数算，不再用整本的 3600s：一批最多
                    # 64 页，卡住时能更快暴露，而不是让用户干等一小时。
                    batch_timeout = max(
                        _BATCH_TIMEOUT_MIN,
                        batch_pages * _BATCH_TIMEOUT_PER_PAGE)
                    plan = {
                        "total_pages": total_pages or 0,
                        "done_pages": done_pages,
                        "batch_index": index,
                        "batch_count": len(batches),
                        "batch_pages": batch_pages,
                        "expected_s": _estimate_parse_seconds(
                            batch_pages, self.tier),
                    }
                else:
                    batch_timeout = poll_timeout
                    plan = None
                sha = self._submit(
                    pdf_path, page_range=batch_range,
                    poll_timeout=batch_timeout, poll_interval=poll_interval,
                    progress_cb=progress_cb, cancel_check=cancel_check,
                    plan=plan)
                done_pages += batch_pages
                if multi:
                    _report(progress_cb, _plan_percent(plan, done_pages),
                            f"已解析 {done_pages}/{total_pages} 页"
                            f"（第 {index}/{len(batches)} 批完成）")
            md = self._fetch_markdown(
                sha, progress_cb=progress_cb, cancel_check=cancel_check,
                poll_interval=poll_interval,
                page_range=page_range or "all")
            md, image_count = self._materialize_images(
                md, job_dir, progress_cb=progress_cb, cancel_check=cancel_check)

        name = f"{pdf_path.stem}.md"
        (job_dir / "result.md").write_text(md, encoding="utf-8")
        json_files = self._copy_doclib_json(sha, job_dir)
        meta = {
            "sha256": sha,
            "tier": self.tier,
            "page_range": page_range or "all",
            "total_pages": total_pages,
            "batch_count": len(batches),
            "batch_ranges": [batch_range for batch_range, _ in batches],
            "md_name": name,
            "json_files": json_files,
            "image_count": image_count,
            "elapsed_s": round(time.time() - started, 1),
            "source_path": str(pdf_path),
            "source_name": pdf_path.name,
        }
        (job_dir / "meta.json").write_text(
            json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        _report(progress_cb, _P_IMAGES_MAX,
                f"完成（{meta['elapsed_s']}s，{image_count} 张图片）")
        return meta

    # ---------- 内部步骤 ----------

    def _url(self, path: str) -> str:
        return f"{self.base_url}{path}"

    @staticmethod
    def _session() -> requests.Session:
        session = requests.Session()
        # 本地回环绝不能走系统代理：Clash 等对 127.0.0.1 的劫持会失败得莫名其妙
        session.trust_env = False
        return session

    def _request(self, method: str, path: str, *, params=None, json=None,
                 timeout=(5, 120)):
        try:
            with self._session() as session:
                resp = session.request(method, self._url(path), params=params,
                                       json=json, timeout=timeout)
        except requests.RequestException as exc:
            raise MineruLocalError(
                f"本地 MinerU 请求失败（{method} {path}）：{exc}") from exc
        if resp.status_code != 200:
            detail = resp.text[:200]
            try:
                body = resp.json()
                if isinstance(body, dict) and isinstance(body.get("error"), dict):
                    error = body["error"]
                    detail = f"{error.get('code', '')} {error.get('message', '')}".strip()
            except ValueError:
                pass
            raise MineruLocalError(
                f"本地 MinerU 接口异常 HTTP {resp.status_code}（{method} {path}）：{detail}")
        try:
            return resp.json()
        except ValueError as exc:
            raise MineruLocalError(
                f"本地 MinerU 返回非 JSON（{method} {path}）") from exc

    def _not_running_hint(self) -> str:
        exe = config.mineru_exe() or "mineru"
        return (f"本地 MinerU 服务未运行（{self.base_url}）。请先启动：\n"
                f'  & "{exe}" server start')

    def _status_body(self) -> dict | None:
        """GET /server/status；连接失败/非 JSON 返回 None。"""
        try:
            with self._session() as session:
                resp = session.get(self._url("/server/status"), timeout=(3, 10))
            return resp.json() if resp.status_code == 200 else {}
        except (requests.RequestException, ValueError):
            return None

    def _server_ready(self) -> bool:
        """doclib 在运行且解析引擎已就绪才返回 True。"""
        body = self._status_body()
        return bool(body and body.get("running") and _engine_ready(body))

    def _wait_ready(self, progress_cb, cancel_check, *, deadline: float) -> None:
        """轮询到 doclib + 解析引擎都就绪；超时则抛 MineruLocalError。

        parse-server 的 ``error_code`` 不能当终态：doclib 会自动重启它
        （max_restart_attempts=3），冷启动首次失败后重来一次通常就绪。
        这里只记录最后一次错误，超时报错时一并给出。
        """
        last_note = -5
        last_error = ""
        while time.time() < deadline:
            _check_cancel(cancel_check)
            body = self._status_body()
            if body and body.get("running") and _engine_ready(body):
                _report(progress_cb, 5, "MinerU 服务已就绪")
                return
            local = ((body or {}).get("parse_server") or {}).get("local") or {}
            if local.get("error_code"):
                last_error = (f"{local.get('error_code')} "
                              f"{local.get('error_msg') or ''}".strip())
            waited = int(_AUTO_START_WAIT_S - (deadline - time.time()))
            if waited - last_note >= 5:
                last_note = waited
                _report(progress_cb, 4, f"等待解析引擎就绪（已等 {waited}s）")
            time.sleep(0.5)
        hint = f"\n（最后一次错误：{last_error}）" if last_error else ""
        raise MineruLocalError(
            self._not_running_hint()
            + f"\n（已尝试自动启动，但服务/解析引擎在 {int(_AUTO_START_WAIT_S)}s 内未就绪）"
            + hint)

    def _ensure_server(self, progress_cb=None, cancel_check=None) -> None:
        """服务未运行时自动拉起（静默、隐藏控制台），引擎就绪后返回。

        拉起失败、引擎报错或等待超时才抛错，并附上可手动执行的启动命令。
        """
        if self._server_ready():
            return
        deadline = time.time() + _AUTO_START_WAIT_S
        body = self._status_body()
        if not body or not body.get("running"):
            _report(progress_cb, 3, "启动 MinerU 服务…")
            started = server_action("start")
            if not started.get("ok"):
                raise MineruLocalError(
                    "本地 MinerU 服务未运行，自动启动失败："
                    f"{started.get('detail') or '未知原因'}")
        self._wait_ready(progress_cb, cancel_check, deadline=deadline)

    def _doc_page_count(self, pdf_path: Path) -> int | None:
        """向 doclib 要文档页数：``/docs/by-path`` 只做 ingest（读元数据入库），
        不触发解析。拿不到时返回 None，调用方回退到整段解析。
        """
        try:
            data = self._request("GET", "/docs/by-path",
                                 params={"path": str(pdf_path)},
                                 timeout=(5, 180))
        except MineruLocalError as exc:
            logger.info("读取页数失败（%s）：%s", pdf_path.name, exc)
            return None
        try:
            count = int(data.get("page_count"))
        except (TypeError, ValueError):
            return None
        return count if count > 0 else None

    def _plan_batches(self, pdf_path: Path, page_range: str,
                      progress_cb=None, cancel_check=None
                      ) -> tuple[int | None, list[tuple[str, int]]]:
        """规划解析批次，返回 (总页数, [(页码范围, 页数)])。

        页数优先从请求范围解析；``all`` 时向 doclib 要（只 ingest 不解析）。
        总页数不超过一批、或页数拿不到时，退化为单批（保持旧行为）。
        """
        text = (page_range or "all").strip() or "all"
        pages = _parse_page_numbers(text)
        total = len(pages) if pages else None
        if pages is None:
            _report(progress_cb, 6, "读取文档页数…")
            count = self._doc_page_count(pdf_path)
            if not count:
                return None, [(text, 0)]
            if count <= _BATCH_PAGES:
                return count, [(text if text != "all" else f"1-{count}", count)]
            return count, _split_page_ranges(list(range(1, count + 1)),
                                             _BATCH_PAGES)
        if len(pages) <= _BATCH_PAGES:
            return total, [(text, len(pages))]
        return total, _split_page_ranges(pages, _BATCH_PAGES)

    def _submit(self, pdf_path: Path, *, page_range: str, poll_timeout: float,
                poll_interval: float, progress_cb, cancel_check,
                engine_retried: bool = False, plan: dict | None = None) -> str:
        # PDF 必须显式传 page_range：省略时 doclib 按"默认前 10 页"解析，长文档
        # 被静默截断；图片等非 PDF 则相反——传 page_range 会被拒（400
        # page_range_invalid），省略即全文档解析。
        base_pages = int(plan.get("done_pages") or 0) if plan else 0
        batch_pages = int(plan.get("batch_pages") or 0) if plan else 0
        payload: dict = {"path": str(pdf_path), "tier": self.tier,
                         "force": False, "remote": False}
        if pdf_path.suffix.lower() == ".pdf":
            payload["page_range"] = page_range
        data = self._request("POST", "/parses", json=payload)
        sha = str(data.get("sha256") or "")
        if not sha:
            raise MineruLocalError(f"本地 MinerU 未返回文档哈希：{data}")
        if data.get("status") == "done":
            _report(progress_cb,
                    _plan_percent(plan, base_pages + batch_pages)
                    if plan else _P_PARSE_MAX,
                    "命中缓存，直接取结果")
            return sha

        ids: list[int] = []
        for key in ("wait_parse_ids", "created_parse_ids", "reused_parse_ids"):
            for value in data.get(key) or []:
                try:
                    parsed = int(value)
                except (TypeError, ValueError):
                    continue
                if parsed not in ids:
                    ids.append(parsed)
        if not ids:
            raise MineruLocalError(
                f"本地 MinerU 未返回待解析任务（status={data.get('status')}）：{data}")

        _report(progress_cb,
                _plan_percent(plan, base_pages) if plan else _P_SUBMIT,
                "解析任务已提交")
        deadline = time.time() + max(30.0, float(poll_timeout))
        started = time.time()
        id_set = set(ids)
        expected_s = _PARSE_EXPECTED_S
        pages: int | None = None
        bar: tuple[int, int] | None = None  # 最近一次读到的进度条（块数）
        bar_ratio = 0.0                     # 本批已完成块比例（阶段切换不回退）
        probed_at = 0.0
        while True:
            _check_cancel(cancel_check)
            # 真实批内进度：每 5s 从 /server/status 透出的 parse-server
            # stderr 尾部取 tqdm 计数；比纯耗时估算可靠得多。
            now = time.time()
            if now - probed_at >= _BAR_PROBE_S:
                probed_at = now
                sample = _bar_from_status(self._status_body())
                if sample is not None:
                    done_blocks, total_blocks = sample
                    if bar is None:
                        # 满条视为上一次解析留下的残留，先不采信
                        if done_blocks < total_blocks:
                            bar = sample
                            bar_ratio = done_blocks / total_blocks
                    else:
                        prev_ratio = bar[0] / bar[1]
                        changed = total_blocks != bar[1]
                        restarted = not changed and done_blocks < bar[0]
                        bar = sample
                        if restarted or (changed and prev_ratio < 0.98):
                            # 上一轮没跑完就换了条/计数回落：多半是上次
                            # 解析的残留或服务端重提，按新的一轮重新计
                            bar_ratio = done_blocks / total_blocks
                        else:
                            # 同一阶段在推进，或上一子阶段跑完后的正常切换
                            # （VLM → OCR 等）：比例只增不减，避免进度倒退
                            bar_ratio = max(bar_ratio,
                                            done_blocks / total_blocks)
            # doclib 的 GET /parses 会忽略 ids 参数（返回全表窗口）——必须用
            # doc_ref 过滤，并在本地按 id 核对；缺任何一个都继续等待。
            info = self._request("GET", "/parses", params={
                "doc_ref": sha, "include_superseded": "true", "limit": 200,
            })
            mine = [p for p in (info.get("parses") or [])
                    if p.get("id") in id_set]
            # 首次拿到记录后按实际 page_range 校准耗时预期（提交前不知道页数；
            # doclib 记录里的 page_range 是本次实际解析范围，最可靠）
            if pages is None:
                for p in mine:
                    pages = _parse_page_count(p.get("page_range"))
                    if pages:
                        expected_s = _estimate_parse_seconds(pages, self.tier)
                        break
            failed = [p for p in mine if p.get("status") == "failed"]
            if failed:
                p = failed[0]
                code = str(p.get("error_code") or "")
                # 引擎刚 healthy 时 doclib 仍可能报 not ready：等真正就绪后
                # 重新提交一次（仅一次，避免 failed 记录不被重跑时死循环）。
                if code == "engine_unavailable" and not engine_retried:
                    _report(progress_cb,
                            _plan_percent(plan, base_pages) if plan else _P_SUBMIT,
                            "解析引擎刚就绪，等待后重试…")
                    self._wait_ready(progress_cb, cancel_check,
                                     deadline=time.time() + _AUTO_START_WAIT_S)
                    return self._submit(
                        pdf_path, page_range=page_range,
                        poll_timeout=poll_timeout, poll_interval=poll_interval,
                        progress_cb=progress_cb, cancel_check=cancel_check,
                        engine_retried=True, plan=plan)
                raise MineruLocalError(
                    "本地 MinerU 解析失败：%s %s"
                    % (code, p.get("error_msg") or ""))
            statuses = {int(p["id"]): str(p.get("status") or "")
                        for p in mine if p.get("id") is not None}
            if all(statuses.get(i) in ("done", "superseded") for i in ids):
                _report(progress_cb,
                        _plan_percent(plan, base_pages + batch_pages)
                        if plan else _P_PARSE_MAX,
                        "本批解析完成" if plan else "解析完成")
                return sha
            elapsed = time.time() - started
            if plan:
                total = max(1, int(plan.get("total_pages") or 0))
                base = int(plan.get("done_pages") or 0)
                batch_pages = max(1, int(plan.get("batch_pages") or 1))
                batch_expected = float(plan.get("expected_s") or expected_s)
                if bar is not None:
                    # 真实块进度：按本批完成比例折算已解析页数。留 2% 给
                    # 收尾，避免进度条贴顶却仍显示「解析中」。
                    inner = min(int(batch_pages * 0.98),
                                int(bar_ratio * batch_pages))
                    pages_now = min(total, base + inner)
                    stage = (f"第 {plan.get('batch_index')}/"
                             f"{plan.get('batch_count')} 批 · "
                             f"约 {pages_now}/{total} 页"
                             f"（{bar[0]}/{bar[1]} 块）")
                else:
                    # 拿不到进度条（纯文本 PDF / 缓存命中等）：退回耗时渐近
                    # 批内最多推进到本批的 90%，不提前吃掉下一批页数。
                    inner = _ease(elapsed, batch_expected, 0,
                                  int(batch_pages * 0.9), creep=True)
                    pages_now = min(total, base + inner)
                    stage = (f"已解析 {base}/{total} 页 · 正在解析第 "
                             f"{plan.get('batch_index')}/{plan.get('batch_count')} 批"
                             f"（{page_range}）")
                _report(progress_cb, _plan_percent(plan, pages_now), stage)
            elif bar is not None:
                if pages:
                    shown = max(1, min(pages, int(round(bar_ratio * pages))))
                    stage = (f"解析中 · 约 {shown}/{pages} 页"
                             f"（{bar[0]}/{bar[1]} 块）")
                else:
                    stage = f"解析中 · {bar[0]}/{bar[1]} 块"
                percent = _P_SUBMIT + int(
                    (_P_PARSE_MAX - _P_SUBMIT - 1) * bar_ratio)
                _report(progress_cb, percent, stage)
            else:
                remaining = expected_s - elapsed
                page_hint = f"，{pages} 页" if pages else ""
                if remaining > 0:
                    stage = (f"解析中（已等待 {int(elapsed)}s{page_hint}，"
                             f"预计还需约 {max(1, int(remaining // 60))} 分钟）")
                else:
                    stage = (f"解析中（已等待 {int(elapsed)}s{page_hint}，"
                             "超过预估，仍在处理）")
                _report(progress_cb,
                        _ease(elapsed, expected_s, _P_SUBMIT, _P_PARSE_MAX,
                              creep=True),
                        stage)
            if time.time() > deadline:
                raise MineruLocalError(
                    f"等待本地 MinerU 解析超时（{int(poll_timeout)}s，任务 {ids}）。"
                    "服务可能仍在处理；稍后重试同一文件即可，已完成页段不会重复解析")
            time.sleep(max(0.5, float(poll_interval)))

    def _fetch_markdown(self, sha: str, *, progress_cb, cancel_check,
                        wait_timeout: float = 300.0,
                        poll_interval: float = 2.0,
                        page_range: str | None = None) -> str:
        """游标分页拉全 Markdown；完成条件以 next_request 为准。

        page_range 必须传本次**实际解析的范围**：服务端按整书页数推进游标，
        只解析前 N 页时若不限定，游标会越过 N 继续请求未解析页段，得到
        not_cached 并一直重试到超时（2026-10-11 诊断出的部分缓存缺陷）。
        """
        chunks: list[str] = []
        params: dict = {"tier": self.tier, "limit": _CONTENT_LIMIT}
        if page_range:
            params["page_range"] = page_range
        deadline = time.time() + max(0.0, float(wait_timeout))
        seen_cursors: set[tuple] = set()
        for page_no in range(_MAX_CONTENT_PAGES):
            _check_cancel(cancel_check)
            while True:
                try:
                    data = self._request(
                        "GET", f"/docs/{sha}/content", params=params)
                    break
                except MineruLocalError as exc:
                    # 解析刚完成、页缓存尚未可见的边缘时序：在时限内重试等待
                    if "not_cached" in str(exc) and time.time() < deadline:
                        time.sleep(max(0.5, float(poll_interval)))
                        continue
                    raise
            chunks.append(str(data.get("content") or ""))
            nxt = data.get("next_request") or {}
            cursor = tuple(str(nxt.get(k) or "") for k in
                           ("page_range", "after", "locator"))
            if not any(cursor) or cursor in seen_cursors:
                _report(progress_cb, _P_CONTENT_MAX,
                        f"内容已取全（{page_no + 1} 段）")
                return "".join(chunks)
            next_range = nxt.get("page_range")
            if page_range and page_range != "all" and next_range:
                clipped = _clip_cursor_range(next_range, page_range)
                if clipped is None:
                    _report(progress_cb, _P_CONTENT_MAX,
                            f"内容已取全（{page_no + 1} 段，止于请求范围）")
                    return "".join(chunks)
                if clipped != next_range:
                    nxt = dict(nxt)
                    nxt["page_range"] = clipped
            seen_cursors.add(cursor)
            params = {"tier": self.tier, "limit": _CONTENT_LIMIT}
            for key in ("page_range", "after", "locator"):
                value = nxt.get(key)
                if value:
                    params[key] = value
            _report(progress_cb,
                    _ease(page_no + 1, 5.0, _P_PARSE_MAX, _P_CONTENT_MAX),
                    f"下载内容（第 {page_no + 2} 段）")
        raise MineruLocalError(
            f"本地 MinerU 内容分页异常：超过 {_MAX_CONTENT_PAGES} 次仍未取完")

    def _materialize_images(self, md: str, job_dir: Path, *, progress_cb,
                            cancel_check) -> tuple[str, int]:
        """把 doc: 定位符导出成 images/ 下真实文件，并把正文引用替换为相对路径。"""
        locators: list[str] = []
        for locator in _LOCATOR_RE.findall(md):
            if locator not in locators:
                locators.append(locator)
        if not locators:
            return md, 0
        images_dir = job_dir / "images"
        images_dir.mkdir(parents=True, exist_ok=True)
        total = len(locators)
        by_locator: dict[str, str] = {}
        for idx, locator in enumerate(locators, start=1):
            _check_cancel(cancel_check)
            parts = _LOCATOR_PARTS_RE.match(locator)
            page = parts.group("page") if parts else "0"
            block = parts.group("block") if parts else None
            stem = f"p{page}_b{block}" if block else f"p{page}"
            existing = sorted(images_dir.glob(f"{stem}.*"))
            if existing:
                target = existing[0]  # 重试场景：已下载的图片直接复用
            else:
                data = self._request("GET", "/content", params={
                    "locator": locator, "format": "image", "image_format": "png",
                })
                asset = data.get("asset") or {}
                source = asset.get("path")
                if not source or not Path(str(source)).is_file():
                    raise MineruLocalError(
                        f"本地 MinerU 图片导出失败：{locator}（asset.path={source}）")
                ext = _MIME_EXT.get(str(asset.get("mime_type") or ""), ".png")
                target = images_dir / f"{stem}{ext}"
                try:
                    shutil.copy2(str(source), target)
                except OSError as exc:
                    raise MineruLocalError(
                        f"本地 MinerU 图片落地失败：{locator} -> {target}（{exc}）") from exc
            by_locator[locator] = target.name
            _report(progress_cb,
                    _ease(idx, total, _P_CONTENT_MAX, _P_IMAGES_MAX),
                    f"导出图片（{idx}/{total}）")

        # 必须整词替换：str.replace 的子串语义会把 block:1 前缀命中 block:13，
        # 产出 images/p3_b1.png3 这类坏引用
        def _replace(match: "re.Match") -> str:
            name = by_locator.get(match.group(0))
            return f"images/{name}" if name else match.group(0)

        md = _LOCATOR_RE.sub(_replace, md)
        return md, total

    def _copy_doclib_json(self, sha: str, job_dir: Path) -> list[str]:
        """把 doclib 缓存里的结构化 JSON 拷入产物目录（result.json / result_<页段>.json）。

        doclib 的 content 接口当前只实现 Markdown（format=json 直接 400，见
        mineru/doclib/server.py），但解析的完整结构化数据（块类型/坐标/页码/
        标题层级）以 JSON 缓存在 ~/.mineru/doclib/parsed/<sha前2位>/<sha>/<tier>/
        下——这里顺带拷出供下游程序消费。缓存目录属 MinerU 内部布局：找不到
        或拷贝失败只记日志跳过，不影响主产物与任务状态。
        """
        tier_dir = (Path.home() / ".mineru" / "doclib" / "parsed"
                    / sha[:2] / sha / self.tier)
        candidates = (sorted(tier_dir.glob("*.json"),
                             key=lambda p: p.stat().st_mtime, reverse=True)
                      if tier_dir.is_dir() else [])
        if not candidates:
            logger.info("doclib 缓存未见结构化 JSON（%s…/%s），跳过",
                        sha[:12], self.tier)
            return []
        # 重跑可能产生同页段的新文件：按页段前缀去重、mtime 降序在前的留最新
        by_range: dict[str, Path] = {}
        for path in candidates:
            by_range.setdefault(path.name.split("_", 1)[0], path)
        single = len(by_range) == 1  # 常见单段：命名为简洁的 result.json
        copied: list[str] = []
        for prefix, src in sorted(by_range.items()):
            name = "result.json" if single else f"result_{prefix}.json"
            try:
                shutil.copy2(src, job_dir / name)
                copied.append(name)
            except OSError as exc:
                logger.warning("结构化 JSON 拷贝失败（%s）：%s", src.name, exc)
        return copied
