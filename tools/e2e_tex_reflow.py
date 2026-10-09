"""端到端冒烟（TeX 重排 / EPUB 转换）：上传 → 提交任务 → 轮询 → 校验产物与下载路由。

用法：.venv\\Scripts\\python.exe tools\\e2e_tex_reflow.py [<pdf路径>] [--cover 封面图] [--mode book|perpage|both] [--toc-columns 1|2] [--photo-scan] [--epub <epub路径>]

前置：工作站服务已在本机 8801 运行（python -m app.main），且 MinerU 服务、
xelatex、「影印书处理」工具链可用（TeX 重排 / EPUB 转换依赖，见 README 环境
变量表）；--photo-scan 还依赖 工具/photo2scan.py 与 调研/扫描化实验/.venv。
PDF 与 --epub 至少给一个；都给了则先跑 EPUB 场景再跑 PDF 场景。

校验内容（TeX 重排）：任务终态 done（error 空）、result 字段齐全（toc_columns
与请求一致、勾选扫描化时 photo_scan=true 且 job_dir 下 <stem>_scan.pdf 存在）、
下载 artifact=pdf/tex/zip 的状态码与内容（PDF 头 %PDF-、book.tex 含 \\title
〔带封面时含 titlepage；目录栏数=2 须含 multicols 多栏块、=1 不得含〕、
zip 成员含 main.tex/_preamble.tex；book 模式请求 zip 应被拒绝 400）。

校验内容（EPUB 转换）：终态 done、result.pdf/tex 为 book.pdf/book.tex、
pages>0、书名覆盖生效（result.title=请求值）、result 不含 mode 键（下载路由
约定）、下载 PDF 头 %PDF-、book.tex 含 \\begin{document}、请求 zip 应被拒绝 400。
"""
from __future__ import annotations

import argparse
import io
import json
import sys
import time
import zipfile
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
        time.sleep(3)
    raise TimeoutError(f"等待任务超时（{int(timeout)}s）")


def _download(base: str, task_id: str, artifact: str) -> requests.Response:
    resp = _SESSION.get(f"{base}/api/tasks/{task_id}/download",
                        params={"artifact": artifact}, timeout=300)
    print(f"  下载 {artifact:4s}: HTTP {resp.status_code} "
          f"{resp.headers.get('content-type', '')} {len(resp.content)}B")
    return resp


def _run_stage(base: str, pdf: Path, tier: str, label: str, mode: str,
               cover: Path | None, timeout: float,
               toc_columns: int = 1, photo_scan: bool = False) -> int:
    print(f"== {label}（mode={mode}，cover={bool(cover)}，"
          f"toc_columns={toc_columns}，photo_scan={photo_scan}）==")
    up = _upload(base, pdf)
    payload = {"input_path": up["path"], "tier": tier, "pages": "all",
               "kind": "tex", "tex_mode": mode, "toc_columns": toc_columns,
               "title": f"E2E·{label}", "author": "e2e_tex_reflow",
               "photo_scan": photo_scan}
    if cover is not None:
        payload["cover_path"] = _upload(base, cover)["path"]
    resp = _SESSION.post(f"{base}/api/tasks", json=payload, timeout=60)
    if resp.status_code != 200:
        print(f"[失败] 建任务 HTTP {resp.status_code}: {resp.text[:300]}")
        return 1
    task = resp.json()["task"]
    print(f"  任务 {task['id']}  params={json.dumps(task['params'], ensure_ascii=False)}")

    fin = _wait(base, task["id"], timeout)
    if fin["status"] != "done":
        print(f"[失败] 终态 {fin['status']}：{(fin.get('error') or '')[:400]}")
        return 1
    res = fin.get("result") or {}
    print("  result:", json.dumps(res, ensure_ascii=False))
    print("  job_dir:", fin["job_dir"])
    if res.get("toc_columns") != toc_columns:
        print(f"[失败] result.toc_columns 应为 {toc_columns}，"
              f"实际 {res.get('toc_columns')}")
        return 1
    if photo_scan:
        if res.get("photo_scan") is not True:
            print("[失败] result.photo_scan 应为 true")
            return 1
        scan_pdf = Path(fin["job_dir"]) / f"{pdf.stem}_scan.pdf"
        if not scan_pdf.is_file():
            print(f"[失败] 扫描化 PDF 缺失：{scan_pdf.name}")
            return 1
        print(f"  扫描化 PDF：{scan_pdf.name}"
              f"（{scan_pdf.stat().st_size / 1024:.0f} KB）")
    elif res.get("photo_scan"):
        print("[失败] 未请求扫描化，但 result.photo_scan 为 true")
        return 1

    pdf_resp = _download(base, task["id"], "pdf")
    if pdf_resp.status_code != 200 or pdf_resp.content[:5] != b"%PDF-":
        print("[失败] PDF 下载异常")
        return 1
    tex_resp = _download(base, task["id"], "tex")
    if tex_resp.status_code != 200:
        print("[失败] tex 下载异常")
        return 1
    if mode == "book":
        tex_text = tex_resp.content.decode("utf-8", "replace")
        if "\\title" not in tex_text:
            print("[失败] book.tex 缺 \\title")
            return 1
        if cover is not None and ("titlepage" not in tex_text
                                  or "includegraphics" not in tex_text):
            print("[失败] 封面块缺失")
            return 1
        if toc_columns == 2 and "\\begin{multicols}{2}" not in tex_text:
            print("[失败] 双栏 book.tex 缺多栏目录块（\\begin{multicols}{2}）")
            return 1
        if toc_columns == 1 and "multicols" in tex_text:
            print("[失败] 单栏 book.tex 不应含 multicols")
            return 1
    zip_resp = _download(base, task["id"], "zip")
    if mode == "perpage":
        if zip_resp.status_code != 200:
            print("[失败] 片段包下载异常")
            return 1
        names = zipfile.ZipFile(io.BytesIO(zip_resp.content)).namelist()
        print(f"    片段包成员 {len(names)} 个：{names[:6]}")
        if "main.tex" not in names or "_preamble.tex" not in names:
            print("[失败] 片段包内容缺失")
            return 1
    elif zip_resp.status_code != 400:
        print("[失败] book 模式请求片段包应被拒绝（400）")
        return 1
    print(f"[通过] {label}")
    return 0


def _run_epub_stage(base: str, epub: Path, timeout: float) -> int:
    print(f"== EPUB 转换（{epub.name}）==")
    up = _upload(base, epub)
    payload = {"input_path": up["path"], "kind": "epub",
               "title": "E2E·epub", "author": "e2e"}
    resp = _SESSION.post(f"{base}/api/tasks", json=payload, timeout=60)
    if resp.status_code != 200:
        print(f"[失败] 建任务 HTTP {resp.status_code}: {resp.text[:300]}")
        return 1
    task = resp.json()["task"]
    print(f"  任务 {task['id']}  params={json.dumps(task['params'], ensure_ascii=False)}")

    fin = _wait(base, task["id"], timeout)
    if fin["status"] != "done":
        print(f"[失败] 终态 {fin['status']}：{(fin.get('error') or '')[:400]}")
        return 1
    res = fin.get("result") or {}
    print("  result:", json.dumps(res, ensure_ascii=False))
    print("  job_dir:", fin["job_dir"])
    if res.get("pdf") != "book.pdf" or res.get("tex") != "book.tex":
        print(f"[失败] result 产物名异常：pdf={res.get('pdf')!r} tex={res.get('tex')!r}")
        return 1
    if not (res.get("pages") or 0) > 0:
        print(f"[失败] result.pages 应为正整数，实际 {res.get('pages')!r}")
        return 1
    if res.get("title") != "E2E·epub" or res.get("author") != "e2e":
        print(f"[失败] 书名 / 作者覆盖未生效："
              f"title={res.get('title')!r} author={res.get('author')!r}")
        return 1
    if "mode" in res:
        print("[失败] EPUB result 不应含 mode 键（下载路由按 mode 分 book/perpage）")
        return 1

    pdf_resp = _download(base, task["id"], "pdf")
    if pdf_resp.status_code != 200 or pdf_resp.content[:5] != b"%PDF-":
        print("[失败] PDF 下载异常")
        return 1
    tex_resp = _download(base, task["id"], "tex")
    if tex_resp.status_code != 200:
        print("[失败] tex 下载异常")
        return 1
    if "\\begin{document}" not in tex_resp.content.decode("utf-8", "replace"):
        print("[失败] book.tex 缺 \\begin{document}")
        return 1
    zip_resp = _download(base, task["id"], "zip")
    if zip_resp.status_code != 400:
        print("[失败] EPUB 结果请求 zip 应被拒绝（400）")
        return 1
    print("[通过] EPUB 转换")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(
        description="TeX 重排 / EPUB 转换端到端冒烟（8801 服务模式）")
    ap.add_argument("pdf", nargs="?", help="测试用 PDF 路径（TeX 重排场景）")
    ap.add_argument("--epub", help="EPUB 转换场景的 .epub 路径（可与 PDF 场景叠加，也可单独跑）")
    ap.add_argument("--cover", help="封面图（png/jpg/pdf）；仅整体重排阶段使用")
    ap.add_argument("--mode", choices=["book", "perpage", "both"], default="both",
                    help="跑哪些 tex 阶段（默认 both：整体带封面 + 逐页无封面）")
    ap.add_argument("--base-url", default="http://127.0.0.1:8801")
    ap.add_argument("--tier", default="standard", help="解析档位")
    ap.add_argument("--toc-columns", type=int, choices=(1, 2), default=1,
                    help="目录栏数（默认 1=单栏、2=双栏；整体/逐页阶段都生效）")
    ap.add_argument("--photo-scan", action="store_true",
                    help="tex 任务勾选「黑白扫描化」预处理（对安排的每个阶段生效）")
    ap.add_argument("--timeout", type=float, default=1500.0,
                    help="单阶段等待上限（秒）")
    args = ap.parse_args()
    if not args.pdf and not args.epub:
        print(__doc__)
        return 2
    pdf = None
    if args.pdf:
        pdf = Path(args.pdf)
        if not pdf.is_file():
            print(f"文件不存在: {pdf}")
            return 2
    epub = None
    if args.epub:
        epub = Path(args.epub)
        if not epub.is_file():
            print(f"文件不存在: {epub}")
            return 2
    cover = Path(args.cover) if args.cover else None
    if cover is not None and not cover.is_file():
        print(f"封面图不存在: {cover}")
        return 2
    if cover is not None and pdf is None:
        print("--cover 仅用于 PDF（TeX 重排）场景")
        return 2

    try:
        ping = _SESSION.get(f"{args.base_url}/api/ping", timeout=10).json()
    except requests.RequestException as exc:
        print(f"工作站服务不可达（{args.base_url}）：{exc}")
        return 2
    print(f"服务 {ping.get('app')} @ {ping.get('port')}")

    rc = 0
    try:
        if epub is not None:
            rc |= _run_epub_stage(args.base_url, epub, args.timeout)
        if pdf is not None:
            if args.mode in ("book", "both"):
                rc |= _run_stage(args.base_url, pdf, args.tier, "整体重排", "book",
                                 cover, args.timeout, args.toc_columns,
                                 photo_scan=args.photo_scan)
            if args.mode in ("perpage", "both"):
                rc |= _run_stage(args.base_url, pdf, args.tier, "逐页重排", "perpage",
                                 None, args.timeout, args.toc_columns,
                                 photo_scan=args.photo_scan)
    except (TimeoutError, requests.RequestException) as exc:
        print(f"[失败] {exc}")
        return 1
    print("E2E 全部通过" if rc == 0 else "E2E 存在失败项")
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
