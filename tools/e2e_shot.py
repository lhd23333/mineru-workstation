"""端到端冒烟（截图转代码）：上传图片 → 轮询 → 校验 md / tex / 详情 / 原图。

用法：.venv\\Scripts\\python.exe tools\\e2e_shot.py <图片路径> [--base http://127.0.0.1:8801] [--timeout 300]

前置：工作站服务已在本机运行，且 MinerU 本地服务可用、本机 pandoc 可用。
注意：轮询必须走 /api/shots（/api/tasks/status 已按 exclude_kind 过滤掉截图）。
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import requests

_SESSION = requests.Session()
_SESSION.trust_env = False  # 本地回环不能走系统代理


def _find(base: str, shot_id: str, timeout: float) -> dict:
    """轮询截图列表直到终态；进度变化时打印一行。"""
    t0 = time.time()
    last = ""
    while time.time() - t0 < timeout:
        data = _SESSION.get(f"{base}/api/shots", params={"limit": 100},
                            timeout=30).json()
        shot = next((s for s in data.get("shots") or []
                     if s["id"] == shot_id), None)
        if shot is None:
            raise RuntimeError("截图列表里找不到刚上传的记录")
        cur = f'{shot["status"]} {shot["progress"]}% {shot["stage"]}'
        if cur != last:
            print(f"  [{int(time.time() - t0):4d}s] {cur}", flush=True)
            last = cur
        if shot["status"] in ("done", "failed", "cancelled", "interrupted"):
            return shot
        time.sleep(1.5)
    raise TimeoutError(f"等待截图转换超时（{int(timeout)}s）")


def main() -> int:
    ap = argparse.ArgumentParser(description="截图转代码 E2E 冒烟")
    ap.add_argument("image", help="源图片路径（PNG / JPG / WebP）")
    ap.add_argument("--base", default="http://127.0.0.1:8801")
    ap.add_argument("--timeout", type=float, default=300.0)
    args = ap.parse_args()
    base = args.base.rstrip("/")
    image = Path(args.image).resolve()
    if not image.is_file():
        print(f"文件不存在: {image}")
        return 2

    print(f"== 截图转代码：{image.name} ==")
    with image.open("rb") as fh:
        resp = _SESSION.post(f"{base}/api/shots",
                             files={"file": (image.name, fh)}, timeout=120)
    if resp.status_code != 200:
        print(f"[失败] 上传 HTTP {resp.status_code}: {resp.text[:300]}")
        return 1
    shot = resp.json()["shot"]
    print(f"  任务 {shot['id']}（{shot['status']}）")

    fin = _find(base, shot["id"], args.timeout)
    if fin["status"] != "done":
        print(f"[失败] 终态 {fin['status']}：{(fin.get('error') or '')[:400]}")
        return 1
    print(f"  完成 · {fin.get('elapsed_s')} s · {fin.get('md_chars')} 字符")

    detail = _SESSION.get(f"{base}/api/shots/{shot['id']}", timeout=60).json()
    md, tex = detail.get("md") or "", detail.get("tex") or ""
    if not md.strip():
        print("[失败] Markdown 为空")
        return 1
    if not fin.get("tex_ok") or not tex.strip():
        print(f"[失败] TeX 未生成：{fin.get('tex_error')}")
        return 1
    if "<!-- page" in md:
        print("[失败] 分页注释未清理")
        return 1
    print("  md  前 120 字:", md.replace("\n", " ")[:120])
    print("  tex 前 120 字:", tex.replace("\n", " ")[:120])

    img = _SESSION.get(f"{base}/api/shots/{shot['id']}/image", timeout=60)
    print(f"  原图 : HTTP {img.status_code} {len(img.content)}B "
          f"{img.headers.get('content-type')}")
    if img.status_code != 200 or not img.content:
        print("[失败] 原图读取异常")
        return 1

    status = _SESSION.get(f"{base}/api/tasks/status", params={"all": 1},
                          timeout=30).json()
    pool = status["active"] + status["done"] + status["stopped"]
    if any(t["id"] == shot["id"] for t in pool):
        print("[失败] 截图记录混进了文件任务列表（exclude_kind 未生效）")
        return 1

    print(f"[通过] md {len(md)} 字符 · tex {len(tex)} 字符")
    return 0


if __name__ == "__main__":
    sys.exit(main())
