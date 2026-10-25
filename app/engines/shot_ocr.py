"""截图转代码引擎：图片 → Markdown（本地 MinerU）→ 可选 LaTeX 片段（pandoc）。

设计取向：
- 复用 ``MineruLocalClient.parse_to_dir``（服务探测、哈希缓存、进度、取消、
  图片导出全部现成）；图片输入不传 page_range（MinerU 对非 PDF 会拒绝）。
- 固定 standard 档：实测同一张图 flash 3.4s 但公式全部退化为
  ``![Formula block]`` 图片占位，standard 21.7s 才输出可用 LaTeX；日常小截图
  常见 4~10s。用户已确认不做快速档切换。
- TeX 是可选产物：pandoc 缺失/报错只写 ``tex_error``，任务仍算完成。
- TeX 图片是可选产物（界面开关控制）：xelatex 编译失败只写 ``image_error``，
  同样不影响任务完成。
- pandoc 的片段输出带着只在 standalone 模板里定义的宏（``\\tightlist``、
  ``\\pandocbounded``），直接贴进普通文档会编译失败，因此统一归一为标准 LaTeX。
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from pathlib import Path

from .. import config
from . import math_style, mineru_local, tex_image

SHOT_TIER = "standard"

# 进度分段（解析走 mineru_local 的 0..88，done 由执行器置 100）
_P_TEX_START = 90
_P_TEX_DONE = 96
_P_IMAGE_START = 97
_P_IMAGE_DONE = 99

_PAGE_MARK_RE = re.compile(r"^\s*<!--\s*page\s+\d+\s+of\s+\d+\s*-->\s*$")
_BLANK_RUN_RE = re.compile(r"\n{3,}")

# pandoc 模板宏 → 标准 LaTeX
_TIGHTLIST_RE = re.compile(r"^\s*\\tightlist\s*$", re.MULTILINE)
_PANDOCBOUNDED_RE = re.compile(
    r"\\pandocbounded\{\\includegraphics(?:\[[^\]]*\])?\{([^{}]*)\}\}")
_STRIKE_RE = re.compile(r"\\st\{")
_MD_IMAGE_RE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_MD_MARK_RE = re.compile(r"^[#>\-*+`~\s]+")

_TEX_ARGS = ["-f", "markdown", "-t", "latex", "--wrap=preserve",
             "--syntax-highlighting=none"]
_TEX_TIMEOUT = 30.0
_SNIPPET_CHARS = 80


class ShotOcrError(RuntimeError):
    """截图转换失败。消息面向用户，可直接进任务错误栏。"""


def _report(progress_cb, percent: int, stage: str) -> None:
    if progress_cb is not None:
        progress_cb(max(0, min(100, int(percent))), stage)


def clean_markdown(md: str) -> str:
    """去掉 MinerU 的分页注释与多余空行；正文其余内容原样保留。"""
    lines = [line for line in (md or "").splitlines()
             if not _PAGE_MARK_RE.match(line)]
    cleaned = _BLANK_RUN_RE.sub("\n\n", "\n".join(lines))
    return cleaned.strip() + "\n" if cleaned.strip() else ""


def normalize_tex(tex: str) -> str:
    """把 pandoc 片段里的模板宏改写成普通 LaTeX 可用的形式。"""
    def _graphics(match: "re.Match") -> str:
        return (r"\includegraphics[width=\linewidth,height=0.8\textheight,"
                r"keepaspectratio]{%s}" % match.group(1))

    tex = _TIGHTLIST_RE.sub("", tex)
    tex = _PANDOCBOUNDED_RE.sub(_graphics, tex)
    tex = _STRIKE_RE.sub(lambda _m: r"\sout{", tex)
    return tex.strip() + "\n" if tex.strip() else ""


def md_to_tex(md: str) -> tuple[str, str]:
    """Markdown → LaTeX 片段；返回 (tex, error)，失败时 tex 为空串。"""
    exe = config.pandoc_exe()
    if not exe:
        return "", ("未找到 pandoc（可安装后重试，或用环境变量 "
                    "WORKSTATION_PANDOC 指定路径）")
    kwargs: dict = {}
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    try:
        proc = subprocess.run(
            [exe, *_TEX_ARGS], input=md, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=_TEX_TIMEOUT, **kwargs)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return "", f"pandoc 执行失败：{exc}"
    if proc.returncode != 0:
        detail = [line.strip() for line in (proc.stderr or "").splitlines()
                  if line.strip()]
        tail = detail[-1] if detail else "无输出"
        return "", f"pandoc 退出码 {proc.returncode}：{tail}"
    tex = normalize_tex(proc.stdout)
    if not tex:
        return "", "pandoc 输出为空"
    return tex, ""


def make_snippet(md: str) -> str:
    """历史列表用的一行摘要：首个非空行，去掉 Markdown 记号与图片引用。"""
    for line in (md or "").splitlines():
        text = _MD_IMAGE_RE.sub("", line)
        text = _MD_MARK_RE.sub("", text).strip()
        if text:
            return text[:_SNIPPET_CHARS]
    return ""


def convert_to_dir(
    image_path,
    job_dir,
    *,
    tier: str = SHOT_TIER,
    render_image: bool = False,
    progress_cb=None,
    cancel_check=None,
    poll_timeout: float = 600.0,
) -> dict:
    """识别截图并写入 job_dir：``result.md`` +（可选）``result.tex`` +
    （可选）``tex_image.png`` + ``meta.json``。

    render_image=True 且生成了 TeX 时，把整段 TeX 编译成长图 PNG；图片是可选
    产物，编译失败只写 ``image_error``，任务仍算完成。
    progress_cb(percent, stage) 报告进度（0..PROGRESS_CAP，done 由调用方置 100）；
    cancel_check() 返回 True 时抛 ``MineruCancelled``（由执行器按取消处理）。
    """
    image_path = Path(image_path)
    job_dir = Path(job_dir)
    if not image_path.is_file():
        raise ShotOcrError(f"截图文件不存在：{image_path.name}")
    job_dir.mkdir(parents=True, exist_ok=True)
    # 重试场景先清掉上一次的产物，避免解析中途失败时详情读到旧内容
    for name in ("result.md", "result.tex", tex_image.OUTPUT_NAME):
        (job_dir / name).unlink(missing_ok=True)
    started = time.time()

    client = mineru_local.MineruLocalClient(tier=tier)
    meta = client.parse_to_dir(
        image_path, job_dir, page_range="all",
        progress_cb=progress_cb, cancel_check=cancel_check,
        poll_timeout=poll_timeout)

    md = clean_markdown((job_dir / "result.md").read_text(encoding="utf-8"))
    if not md:
        raise ShotOcrError(
            "未从截图中识别出文字（图片可能为空、过小或格式不受支持）")
    # 输出习惯（matter：行内公式 displaystyle / 微分 d 用 \mathrm）
    md = math_style.style_markdown(md)
    # 回写清理后的正文：详情页与历史摘要都直接读 result.md
    (job_dir / "result.md").write_text(md, encoding="utf-8")

    _report(progress_cb, _P_TEX_START, "生成 LaTeX 片段")
    tex, tex_error = md_to_tex(md)
    if tex:
        (job_dir / "result.tex").write_text(tex, encoding="utf-8")
        _report(progress_cb, _P_TEX_DONE, "TeX 片段已生成")
    else:
        _report(progress_cb, _P_TEX_DONE, f"未生成 TeX：{tex_error}")

    # 可选：把整段 TeX 编译为可预览/复制的长图（失败不影响任务完成）
    image: dict = {}
    image_error = ""
    if render_image and tex:
        _report(progress_cb, _P_IMAGE_START, "编译 TeX 图片")
        try:
            image = tex_image.render_to_png(
                tex, job_dir, cancel_check=cancel_check)
            _report(progress_cb, _P_IMAGE_DONE, "TeX 图片已生成")
        except tex_image.TexImageCancelled:
            raise mineru_local.MineruCancelled("任务已取消") from None
        except tex_image.TexImageError as exc:
            image_error = str(exc)
            _report(progress_cb, _P_IMAGE_DONE, f"未生成图片：{exc}")

    meta.update({
        "md_chars": len(md),
        "snippet": make_snippet(md),
        "tex_ok": bool(tex),
        "tex_error": tex_error,
        "image": bool(image.get("png")),
        "image_error": image_error,
        "image_pages": image.get("pages"),
        "image_width": image.get("width"),
        "image_height": image.get("height"),
        "elapsed_s": round(time.time() - started, 1),
    })
    (job_dir / "meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return meta
