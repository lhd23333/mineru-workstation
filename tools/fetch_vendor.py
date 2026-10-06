"""下载前端 vendor 资源（marked / KaTeX）到 static/vendor/。

一次性工具，需要网络（jsDelivr CDN）；重跑会覆盖已有文件。
用法：.venv\\Scripts\\python.exe tools\\fetch_vendor.py
"""
from __future__ import annotations

import re
import sys
import urllib.request
from pathlib import Path

KATEX_VERSION = "0.16.21"
BASE = Path(__file__).resolve().parent.parent
VENDOR = BASE / "static" / "vendor"

FILES = [
    ("marked",
     "https://cdn.jsdelivr.net/npm/marked/marked.min.js",
     VENDOR / "marked.min.js"),
    ("katex.js",
     f"https://cdn.jsdelivr.net/npm/katex@{KATEX_VERSION}/dist/katex.min.js",
     VENDOR / "katex" / "katex.min.js"),
    ("katex.css",
     f"https://cdn.jsdelivr.net/npm/katex@{KATEX_VERSION}/dist/katex.min.css",
     VENDOR / "katex" / "katex.min.css"),
    ("auto-render",
     f"https://cdn.jsdelivr.net/npm/katex@{KATEX_VERSION}/dist/contrib/auto-render.min.js",
     VENDOR / "katex" / "contrib" / "auto-render.min.js"),
]


def fetch(url: str, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    with urllib.request.urlopen(url, timeout=60) as resp:
        dest.write_bytes(resp.read())


def main() -> int:
    for name, url, dest in FILES:
        print(f"[{name}] -> {dest.relative_to(BASE)}")
        fetch(url, dest)

    # 字体：从 katex.min.css 解析 woff2 引用逐个下载（现代浏览器只需 woff2）
    css = (VENDOR / "katex" / "katex.min.css").read_text(encoding="utf-8")
    fonts = sorted(set(re.findall(r"url\((fonts/[^)]+?\.woff2)\)", css)))
    for rel in fonts:
        fetch(f"https://cdn.jsdelivr.net/npm/katex@{KATEX_VERSION}/dist/{rel}",
              VENDOR / "katex" / rel)
    print(f"完成：{len(FILES)} 个文件 + {len(fonts)} 个字体")
    return 0


if __name__ == "__main__":
    sys.exit(main())
