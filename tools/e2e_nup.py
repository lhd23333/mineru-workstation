"""端到端冒烟（缩印）：上传 → 建 nup 任务 → 轮询 → 校验产物与下载路由。

用法：.venv\\Scripts\\python.exe tools\\e2e_nup.py <pdf路径> [--base http://127.0.0.1:8801] [--timeout 300] [--per-sheet 2|4|6] [--frame]

前置：工作站服务已在本机运行（python -m app.main），且「影印书处理」仓库的
工具/pdf_nup.py 与仓库根 .venv（pymupdf）可用（见 README 环境变量表）。

校验内容：终态 done、params.per_sheet / cols / rows 与 --per-sheet 的版式一致
（2→1×2、4→2×2、6→2×3）、params.frame = --frame、result.frame 与之一致、
result.pdf 为 <stem>_nup{N}.pdf（--frame 时为 <stem>_nup{N}_黑框.pdf）、
result.pages 与引擎报告一致且 sheets = ceil(pages/N)、下载 artifact=pdf 为
%PDF- 且字节数 > 0、请求 artifact=tex 应被拒绝 400。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import requests

_SESSION = requests.Session()
_SESSION.trust_env = False  # 本地回环不能走系统代理（Clash 等会失败得莫名其妙）


def _upload(base: str, path: Path) -> dict:
    with path.open("rb") as fh:
        resp = _SESSION.post(f"{base}/api/upload",
                             files={"file": (path.name, fh)}, timeout=300)
    resp.raise_for_status()
    return resp.json()


def _wait(base: str, task_id: str, timeout: float) -> dict:
    """轮询到终态；进度变化时打印一行。"""
    t0 = time.time()
    last = ""
    while time.time() - t0 < timeout:
        data = _SESSION.get(f"{base}/api/tasks/status",
                            params={"all": 1}, timeout=30).json()
        pool = data["active"] + data["done"] + data["stopped"]
        task = next((t for t in pool if t["id"] == task_id), None)
        if task is None:
            time.sleep(2)
            continue
        cur = f'{task["status"]} {task["progress"]}% {task["stage"]}'
        if cur != last:
            print(f"  [{int(time.time() - t0):4d}s] {cur}", flush=True)
            last = cur
        if task["status"] in ("done", "failed", "cancelled", "interrupted"):
            return task
        time.sleep(2)
    raise TimeoutError(f"等待任务超时（{int(timeout)}s）")


def main() -> int:
    ap = argparse.ArgumentParser(description="缩印 E2E 冒烟")
    ap.add_argument("pdf", help="源 PDF 路径")
    ap.add_argument("--base", default="http://127.0.0.1:8801")
    ap.add_argument("--timeout", type=float, default=300.0)
    ap.add_argument("--per-sheet", type=int, choices=(2, 4, 6), default=6,
                    help="每面页数（2 / 4 / 6，默认 6）")
    ap.add_argument("--frame", action="store_true",
                    help="走「加黑框」档（验证 frame 参数全链路透传；默认无框档）")
    args = ap.parse_args()
    layouts = {2: (1, 2), 4: (2, 2), 6: (2, 3)}
    per = args.per_sheet
    per_cols, per_rows = layouts[per]
    base = args.base.rstrip("/")
    pdf = Path(args.pdf).resolve()
    if not pdf.is_file():
        print(f"文件不存在: {pdf}")
        return 2

    print(f"== 缩印（每面 {per} 页）：{pdf.name} ==")
    up = _upload(base, pdf)
    resp = _SESSION.post(
        f"{base}/api/tasks",
        json={"input_path": up["path"], "kind": "nup", "frame": args.frame,
              "per_sheet": per},
        timeout=60)
    if resp.status_code != 200:
        print(f"[失败] 建任务 HTTP {resp.status_code}: {resp.text[:300]}")
        return 1
    task = resp.json()["task"]
    print(f"  任务 {task['id']}  params={json.dumps(task['params'], ensure_ascii=False)}")

    fin = _wait(base, task["id"], args.timeout)
    if fin["status"] != "done":
        print(f"[失败] 终态 {fin['status']}：{(fin.get('error') or '')[:400]}")
        return 1
    res = fin.get("result") or {}
    print("  result:", json.dumps(res, ensure_ascii=False))
    print("  job_dir:", fin["job_dir"])

    params = task.get("params") or {}
    if (params.get("per_sheet"), params.get("cols"), params.get("rows")) != (
            per, per_cols, per_rows):
        print(f"[失败] params 应为 per_sheet={per} cols/rows={per_cols}/{per_rows}，"
              f"实际 {params}")
        return 1
    if bool(params.get("frame")) != bool(args.frame):
        print(f"[失败] params.frame 应为 {args.frame}，实际 {params.get('frame')}")
        return 1
    if bool(res.get("frame")) != bool(args.frame):
        print(f"[失败] result.frame 应为 {args.frame}，实际 {res.get('frame')}")
        return 1
    if res.get("per_sheet") != per:
        print(f"[失败] result.per_sheet 应为 {per}，实际 {res.get('per_sheet')}")
        return 1
    # 产物名跟随服务端实际 input（inbox 防重名会给文件加数字前缀，
    # 不能用本地文件名推断）；黑框版后缀为 _nup{N}_黑框（与无框版区分）
    input_name = fin.get("input_name") or task.get("input_name") or pdf.name
    suffix = f"_nup{per}_黑框" if args.frame else f"_nup{per}"
    want_pdf = f"{Path(input_name).stem}{suffix}.pdf"
    if res.get("pdf") != want_pdf:
        print(f"[失败] result.pdf 应为 {want_pdf}，实际 {res.get('pdf')}")
        return 1
    pages, sheets = res.get("pages") or 0, res.get("sheets") or 0
    if pages < 1 or sheets != (pages + per - 1) // per:
        print(f"[失败] 页数/面数不自洽：pages={pages} sheets={sheets} "
              f"per_sheet={per}")
        return 1

    r = _SESSION.get(f"{base}/api/tasks/{task['id']}/download",
                     params={"artifact": "pdf"}, timeout=300)
    print(f"  下载 pdf : HTTP {r.status_code} {len(r.content)}B")
    if r.status_code != 200 or r.content[:5] != b"%PDF-" or not r.content:
        print("[失败] PDF 下载异常")
        return 1
    r_tex = _SESSION.get(f"{base}/api/tasks/{task['id']}/download",
                         params={"artifact": "tex"}, timeout=60)
    print(f"  下载 tex : HTTP {r_tex.status_code}（应被拒绝 400）")
    if r_tex.status_code != 400:
        print("[失败] nup 任务不应有 tex 产物")
        return 1

    print(f"[通过] {pages} 页 → {sheets} 面；产物 {want_pdf}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
