"""截图转代码引擎单元测试：正文清理 / TeX 归一 / pandoc 降级 / 产物落盘。

不启动 MinerU 与 pandoc：客户端与 subprocess 都用桩替换，只验证本模块的编排。
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from app.engines import shot_ocr


def test_clean_markdown_strips_page_markers():
    md = "# 题\n\n<!-- page 1 of 1 -->\n\n\n正文 $x^2$\n\n<!-- page 2 of 2 -->\n"
    assert shot_ocr.clean_markdown(md) == "# 题\n\n正文 $x^2$\n"


def test_clean_markdown_blank_when_only_markers():
    assert shot_ocr.clean_markdown("<!-- page 1 of 1 -->\n") == ""
    assert shot_ocr.clean_markdown("") == ""


def test_normalize_tex_rewrites_pandoc_macros():
    raw = (
        "\\tightlist\n"
        "\\pandocbounded{\\includegraphics[keepaspectratio]{images/a.png}}\n"
        "\\st{旧}\n"
    )
    out = shot_ocr.normalize_tex(raw)
    assert "\\tightlist" not in out
    assert "\\pandocbounded" not in out
    assert ("\\includegraphics[width=\\linewidth,height=0.8\\textheight,"
            "keepaspectratio]{images/a.png}") in out
    assert "\\sout{旧}" in out


def test_normalize_tex_blank():
    assert shot_ocr.normalize_tex("  \n\n") == ""


def test_md_to_tex_missing_pandoc(monkeypatch):
    monkeypatch.setattr(shot_ocr.config, "pandoc_exe", lambda: None)
    tex, err = shot_ocr.md_to_tex("hello")
    assert tex == ""
    assert "pandoc" in err


def test_md_to_tex_pandoc_failure(monkeypatch):
    monkeypatch.setattr(shot_ocr.config, "pandoc_exe", lambda: "pandoc")
    monkeypatch.setattr(
        shot_ocr.subprocess, "run",
        lambda *a, **k: SimpleNamespace(returncode=2, stdout="",
                                        stderr="bad input\nboom\n"))
    tex, err = shot_ocr.md_to_tex("hello")
    assert tex == ""
    assert "退出码 2" in err and "boom" in err


def test_md_to_tex_success_normalizes(monkeypatch):
    monkeypatch.setattr(shot_ocr.config, "pandoc_exe", lambda: "pandoc")
    monkeypatch.setattr(
        shot_ocr.subprocess, "run",
        lambda *a, **k: SimpleNamespace(returncode=0,
                                        stdout="\\tightlist\nbody\n", stderr=""))
    tex, err = shot_ocr.md_to_tex("hello")
    assert err == ""
    assert tex == "body\n"


def test_make_snippet_skips_markers_and_images():
    md = "\n![img](images/1.png)\n## 结论\n正文"
    assert shot_ocr.make_snippet(md) == "结论"
    assert shot_ocr.make_snippet("") == ""


class _FakeClient:
    def __init__(self, tier=None):
        self.tier = tier
        self.md = ("<!-- page 1 of 1 -->\n\n# 标题\n\n"
                   "公式 $a+b$ 与 $\\frac{d y}{d x}$\n")

    def parse_to_dir(self, path, job_dir, **kwargs):
        (Path(job_dir) / "result.md").write_text(self.md, encoding="utf-8")
        return {"tier": self.tier, "pages": 1}


@pytest.fixture()
def fake_engine(monkeypatch, tmp_path):
    client = _FakeClient()
    monkeypatch.setattr(shot_ocr.mineru_local, "MineruLocalClient",
                        lambda tier=None: client)
    image = tmp_path / "input.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\n")
    return image, client


def test_convert_to_dir_without_pandoc(fake_engine, tmp_path, monkeypatch):
    image, _ = fake_engine
    monkeypatch.setattr(shot_ocr.config, "pandoc_exe", lambda: None)
    job = tmp_path / "job"
    meta = shot_ocr.convert_to_dir(image, job)

    assert (job / "result.md").read_text(encoding="utf-8") == \
        "# 标题\n\n公式 $\\displaystyle a+b$ 与 " \
        "$\\displaystyle \\frac{\\mathrm{d} y}{\\mathrm{d} x}$\n"
    assert not (job / "result.tex").exists()
    assert meta["tex_ok"] is False
    assert "pandoc" in meta["tex_error"]
    assert meta["md_chars"] > 0
    assert meta["snippet"] == "标题"
    assert meta["elapsed_s"] >= 0
    assert Path(job / "meta.json").is_file()


def test_convert_to_dir_writes_tex(fake_engine, tmp_path, monkeypatch):
    image, _ = fake_engine
    monkeypatch.setattr(shot_ocr.config, "pandoc_exe", lambda: "pandoc")
    monkeypatch.setattr(
        shot_ocr.subprocess, "run",
        lambda *a, **k: SimpleNamespace(
            returncode=0, stdout="\\tightlist\n\\section{标题}\n", stderr=""))
    job = tmp_path / "job"
    meta = shot_ocr.convert_to_dir(image, job)
    assert meta["tex_ok"] is True
    assert meta["tex_error"] == ""
    assert (job / "result.tex").read_text(encoding="utf-8") == "\\section{标题}\n"


def test_convert_to_dir_clears_stale_outputs(fake_engine, tmp_path, monkeypatch):
    image, client = fake_engine
    job = tmp_path / "job"
    job.mkdir()
    (job / "result.md").write_text("旧内容", encoding="utf-8")
    (job / "result.tex").write_text("旧 TeX", encoding="utf-8")
    monkeypatch.setattr(shot_ocr.config, "pandoc_exe", lambda: None)

    shot_ocr.convert_to_dir(image, job)
    assert "旧内容" not in (job / "result.md").read_text(encoding="utf-8")
    assert not (job / "result.tex").exists()


def test_convert_to_dir_empty_result_raises(fake_engine, tmp_path, monkeypatch):
    image, client = fake_engine
    client.md = "<!-- page 1 of 1 -->\n"
    monkeypatch.setattr(shot_ocr.config, "pandoc_exe", lambda: None)
    with pytest.raises(shot_ocr.ShotOcrError):
        shot_ocr.convert_to_dir(image, tmp_path / "job")


def _fake_tex(monkeypatch):
    monkeypatch.setattr(shot_ocr.config, "pandoc_exe", lambda: "pandoc")
    monkeypatch.setattr(
        shot_ocr.subprocess, "run",
        lambda *a, **k: SimpleNamespace(
            returncode=0, stdout="\\section{标题}\n", stderr=""))


def test_convert_to_dir_renders_tex_image(fake_engine, tmp_path, monkeypatch):
    image, _ = fake_engine
    _fake_tex(monkeypatch)
    calls = []

    def fake_render(tex, job, **kwargs):
        calls.append(tex)
        (Path(job) / "tex_image.png").write_bytes(b"\x89PNG\r\n\x1a\n")
        return {"png": "tex_image.png", "pages": 1, "width": 10, "height": 8}

    monkeypatch.setattr(shot_ocr.tex_image, "render_to_png", fake_render)
    job = tmp_path / "job"
    meta = shot_ocr.convert_to_dir(image, job, render_image=True)
    assert calls == ["\\section{标题}\n"]
    assert meta["image"] is True
    assert meta["image_pages"] == 1
    assert meta["image_width"] == 10
    assert meta["image_error"] == ""
    assert (job / "tex_image.png").is_file()


def test_convert_to_dir_image_failure_is_not_fatal(fake_engine, tmp_path,
                                                   monkeypatch):
    image, _ = fake_engine
    _fake_tex(monkeypatch)

    def boom(*args, **kwargs):
        raise shot_ocr.tex_image.TexImageError("xelatex 编译失败：! Undefined")

    monkeypatch.setattr(shot_ocr.tex_image, "render_to_png", boom)
    meta = shot_ocr.convert_to_dir(image, tmp_path / "job", render_image=True)
    assert meta["tex_ok"] is True
    assert meta["image"] is False
    assert "xelatex" in meta["image_error"]


def test_convert_to_dir_clears_stale_image_on_failure(fake_engine, tmp_path,
                                                      monkeypatch):
    image, _ = fake_engine
    _fake_tex(monkeypatch)
    job = tmp_path / "job"
    job.mkdir()
    (job / "tex_image.png").write_bytes(b"old")

    def boom(*args, **kwargs):
        raise shot_ocr.tex_image.TexImageError("xelatex 编译失败")

    monkeypatch.setattr(shot_ocr.tex_image, "render_to_png", boom)
    meta = shot_ocr.convert_to_dir(image, job, render_image=True)
    assert meta["image"] is False
    assert not (job / "tex_image.png").exists()   # 旧图不残留


def test_convert_to_dir_skips_image_without_flag(fake_engine, tmp_path,
                                                 monkeypatch):
    image, _ = fake_engine
    _fake_tex(monkeypatch)

    def fail(*args, **kwargs):
        raise AssertionError("关闭开关时不应编译图片")

    monkeypatch.setattr(shot_ocr.tex_image, "render_to_png", fail)
    meta = shot_ocr.convert_to_dir(image, tmp_path / "job")
    assert meta["image"] is False
    assert meta["image_error"] == ""
