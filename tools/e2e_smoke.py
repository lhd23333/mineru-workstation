"""端到端冒烟：上传指定 PDF → 提交任务 → 轮询到终态 → 打印结果摘要。

用法：.venv\\Scripts\\python.exe tools\\e2e_smoke.py <pdf路径> [档位，默认 standard]
前置：工作站服务已在本机 8801 端口运行，且 MinerU 服务可用。
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import requests

BASE = "http://127.0.0.1:8801"


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    pdf = Path(sys.argv[1])
    tier = sys.argv[2] if len(sys.argv) > 2 else "standard"
    if not pdf.is_file():
        print(f"文件不存在: {pdf}")
        return 2

    with pdf.open("rb") as f:
        resp = requests.post(
            f"{BASE}/api/upload",
            files={"file": (pdf.name, f, "application/pdf")},
            timeout=300,
        )
    resp.raise_for_status()
    uploaded = resp.json()
    print(f"[上传] {pdf.name} -> {uploaded['path']}")

    resp = requests.post(
        f"{BASE}/api/tasks",
        json={"input_path": uploaded["path"], "tier": tier, "pages": "all"},
        timeout=30,
    )
    resp.raise_for_status()
    task = resp.json()["task"]
    tid = task["id"]
    print(f"[提交] task_id={tid} tier={tier}")

    timeout_s = int(sys.argv[3]) if len(sys.argv) > 3 else 900
    deadline = time.time() + timeout_s
    last = None
    while time.time() < deadline:
        time.sleep(2)
        resp = requests.get(f"{BASE}/api/tasks/status", timeout=15)
        resp.raise_for_status()
        groups = resp.json()
        found = None
        for group in ("active", "done", "stopped"):
            for t in groups.get(group, []):
                if t["id"] == tid:
                    found = t
                    break
            if found:
                break
        if not found:
            print("[警告] 任务不在状态列表中")
            return 1
        line = f"{found['status']:<10} {found['progress']:>3}% {found.get('stage') or ''}"
        if line != last:
            print(f"[进度] {line}")
            last = line
        if found["status"] in ("done", "failed", "cancelled", "interrupted"):
            print("[终态]", json.dumps(found, ensure_ascii=False, indent=2))
            if found["status"] == "done":
                r = requests.get(f"{BASE}/api/tasks/{tid}/preview", timeout=30)
                r.raise_for_status()
                preview = r.json()
                content = preview.get("md", "")
                print(f"[预览] 长度 {len(content)} 字符，前 400 字：")
                print(content[:400])
            return 0 if found["status"] == "done" else 1
    print("[超时] 未在期限内到达终态")
    return 1


if __name__ == "__main__":
    sys.exit(main())
