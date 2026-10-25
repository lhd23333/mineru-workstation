"""TeX 长图引擎单元测试：文档包装 / 裁白边 / 拼接 / 真实编译。

真实编译用例依赖本机 xelatex + pdftoppm（MiKTeX），缺失时自动跳过；
其余用例只用 Pillow 合成图片，不启动任何外部程序。
"""
from __future__ import annotations

from pathlib import Path

import pytest

from PIL import Image

from app import config
from app.engines import tex_image


def test_build_document_wraps_fragment():
    doc = tex_image._build_document("正文 $x^2$")
    assert doc.startswith("\\documentclass")
    assert "\\begin{document}" in doc
    assert "正文 $x^2$" in doc
    assert doc.rstrip().endswith("\\end{document}")


def test_build_document_rejects_empty():
    with pytest.raises(tex_image.TexImageError):
        tex_image._build_document("   \n")


def test_trim_white_crops_page_margins():
    img = Image.new("RGB", (200, 100), "white")
    for x in range(50, 150):
        for y in range(30, 70):
            img.putpixel((x, y), (0, 0, 0))
    trimmed = tex_image._trim_white(img)
    assert trimmed.width < img.width
    assert trimmed.height < img.height
    # 黑块 100x40，四周各留 4 px 余量
    assert trimmed.size == (108, 48)


def test_trim_white_keeps_blank_page():
    img = Image.new("RGB", (40, 30), "white")
    assert tex_image._trim_white(img).size == (40, 30)


def test_compose_stacks_pages_vertically():
    pages = [Image.new("RGB", (100, 40), "white"),
             Image.new("RGB", (100, 60), "white")]
    canvas = tex_image._compose(pages)
    assert canvas.size == (100 + 2 * tex_image._MARGIN_PX,
                           40 + 60 + tex_image._PAGE_GAP_PX
                           + 2 * tex_image._MARGIN_PX)


def test_compose_scales_when_too_large(monkeypatch):
    monkeypatch.setattr(tex_image, "_MAX_PIXELS", 50_000)
    pages = [Image.new("RGB", (1000, 1000), "white")]
    canvas = tex_image._compose(pages)
    assert canvas.width * canvas.height <= 50_000


def _has_tex_tools() -> bool:
    return bool(config.xelatex_exe() and config.pdftoppm_exe())


@pytest.mark.skipif(not _has_tex_tools(), reason="需要 xelatex 与 pdftoppm")
def test_render_to_png_real_compile(tmp_path):
    meta = tex_image.render_to_png(
        "中文公式 $\\displaystyle \\frac{1}{2}$ 与段落。", tmp_path)
    target = tmp_path / tex_image.OUTPUT_NAME
    assert target.is_file()
    assert meta["png"] == tex_image.OUTPUT_NAME
    assert meta["pages"] >= 1
    assert meta["width"] > 100 and meta["height"] > 50
    with Image.open(target) as img:
        assert img.mode == "RGB"
        # 裁过白边：不是整张纯白
        assert img.convert("L").point(lambda v: 255 if v < 250 else 0).getbbox()


def test_render_to_png_missing_xelatex(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "xelatex_exe", lambda: None)
    with pytest.raises(tex_image.TexImageError):
        tex_image.render_to_png("$x$", tmp_path)


def test_render_to_png_missing_pdftoppm(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "xelatex_exe", lambda: "xelatex")
    monkeypatch.setattr(config, "pdftoppm_exe", lambda: None)
    with pytest.raises(tex_image.TexImageError):
        tex_image.render_to_png("$x$", tmp_path)


def test_render_to_png_reports_cancel(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "xelatex_exe", lambda: "xelatex")
    monkeypatch.setattr(config, "pdftoppm_exe", lambda: "pdftoppm")
    with pytest.raises(tex_image.TexImageCancelled):
        tex_image.render_to_png("$x$", tmp_path, cancel_check=lambda: True)


@pytest.mark.skipif(not _has_tex_tools(), reason="需要 xelatex 与 pdftoppm")
def test_render_to_png_bad_tex(tmp_path):
    with pytest.raises(tex_image.TexImageError) as exc:
        tex_image.render_to_png("\\begin{itemize}", tmp_path)
    assert "xelatex" in str(exc.value)
    assert not (tmp_path / tex_image.OUTPUT_NAME).exists()


def test_config_pdftoppm_prefers_xelatex_sibling(tmp_path, monkeypatch):
    fake = tmp_path / "xelatex.exe"
    fake.write_bytes(b"")
    sibling = tmp_path / "pdftoppm.exe"
    sibling.write_bytes(b"")
    monkeypatch.setattr(config, "xelatex_exe", lambda: str(fake))
    monkeypatch.delenv("WORKSTATION_PDFTOPPM", raising=False)
    assert config.pdftoppm_exe() == str(sibling)
