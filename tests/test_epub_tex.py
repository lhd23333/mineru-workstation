"""EPUB 转换线单元测试：进度锚点 / 元数据正则 / 页数解析 / API 参数校验 / 配置探测。

不启动服务、不跑 xelatex——只测纯函数与参数校验；端到端见
tools/e2e_tex_reflow.py --epub。
"""
from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import HTTPException

from app import config
from app.engines import epub_tex
from app.routes.api import CreateTaskPayload, _validate_epub_params


class TestMatchLine:
    """工具 stdout 锚点 → (percent, stage, files_total)；files_total 仅 [i/n] 行有值。"""

    def test_spine_line(self):
        pct, stage, files = epub_tex._match_line("  [3/10] text/part0003.html")
        assert pct == epub_tex._P_PARSE_LO + int(
            (epub_tex._P_PARSE_HI - epub_tex._P_PARSE_LO) * 3 / 10)
        assert "3/10" in stage
        assert files == 10

    def test_spine_bounds(self):
        pct_first, _, _ = epub_tex._match_line("  [1/4] a.html")
        pct_last, _, _ = epub_tex._match_line("  [4/4] d.html")
        assert pct_first == epub_tex._P_PARSE_LO + 13  # int(52/4)
        assert pct_last == epub_tex._P_PARSE_HI

    def test_tex_done_and_pdf(self):
        assert epub_tex._match_line("完成: /x/book.tex")[0] == epub_tex._P_TEX_DONE
        assert epub_tex._match_line("  PDF: /x/book.pdf（20.7 MB）")[0] == epub_tex._P_PDF

    def test_xelatex_passes(self):
        assert epub_tex._match_line("  xelatex 第 1 遍…")[0] == epub_tex._P_XELATEX1
        assert epub_tex._match_line("  xelatex 第 2 遍…")[0] == epub_tex._P_XELATEX2

    def test_unrelated_lines_none(self):
        assert epub_tex._match_line("  标题 335 | 脚注 1897（兜底 219）") is None
        assert epub_tex._match_line("  标题: X | 作者: Y") is None  # 由 _META_RE 处理
        assert epub_tex._match_line("普通噪声行") is None

    def test_progress_ordering_and_cap(self):
        # 分段必须单调、封顶 PROGRESS_CAP（只有 done 才是 100）
        assert (epub_tex._P_PARSE_HI < epub_tex._P_TEX_DONE
                < epub_tex._P_XELATEX1 < epub_tex._P_XELATEX2 < epub_tex._P_PDF)
        assert epub_tex._P_PDF == epub_tex.PROGRESS_CAP


class TestMetaRe:
    def test_parses_effective_meta(self):
        m = epub_tex._META_RE.search(
            "  标题: 资本论(1-3)(套装共3册) | 作者: 中共中央编译局")
        assert m is not None
        assert m.group(1) == "资本论(1-3)(套装共3册)"
        assert m.group(2) == "中共中央编译局"

    def test_statistics_line_not_matched(self):
        # 统计行同样以「标题」开头（无冒号），不得被当成元数据
        assert epub_tex._META_RE.search("  标题 335 | 脚注 1897（兜底 219）") is None


class TestReadPages:
    def test_reads_output_written(self, tmp_path):
        log = tmp_path / "book.log"
        log.write_text(
            "log head\nOutput written on book.pdf (1161 pages, 20726727 bytes).\n",
            encoding="utf-8")
        assert epub_tex._read_pages(log) == 1161

    def test_missing_file_zero(self, tmp_path):
        assert epub_tex._read_pages(tmp_path / "absent.log") == 0

    def test_no_match_zero(self, tmp_path):
        log = tmp_path / "book.log"
        log.write_text("no page count here", encoding="utf-8")
        assert epub_tex._read_pages(log) == 0


class TestFriendlyError:
    def test_badzip_readable(self):
        msg = epub_tex._friendly_error(
            1, ["Traceback", "zipfile.BadZipFile: File is not a zip file"])
        assert "无法读取 EPUB" in msg

    def test_other_keeps_tail(self):
        msg = epub_tex._friendly_error(3, ["xelatex: fatal error", "job aborted"])
        assert "退出码 3" in msg
        assert "xelatex: fatal error" in msg


class TestValidateEpubParams:
    def _payload(self, **kw):
        return CreateTaskPayload(input_path="x.epub", kind="epub", **kw)

    def test_strip_and_return(self):
        r = _validate_epub_params(
            self._payload(title="  资本论  ", author=" 编译局 "), Path("x.epub"))
        assert r == {"title": "资本论", "author": "编译局"}

    def test_empty_ok(self):
        assert _validate_epub_params(self._payload(), Path("x.epub")) == {
            "title": "", "author": ""}

    def test_non_epub_suffix_400(self):
        with pytest.raises(HTTPException) as ei:
            _validate_epub_params(self._payload(), Path("x.pdf"))
        assert ei.value.status_code == 400

    def test_too_long_400(self):
        with pytest.raises(HTTPException) as ei:
            _validate_epub_params(self._payload(title="长" * 121), Path("x.epub"))
        assert ei.value.status_code == 400


class TestConfigProbe:
    def test_epub_probe_follows_repo_layout(self, tmp_path, monkeypatch):
        monkeypatch.setenv("WORKSTATION_SCAN2TEX_DIR", str(tmp_path))
        assert config.epub_to_tex_script() is None          # 空目录
        tools = tmp_path / "工具"
        tools.mkdir()
        (tools / "json_to_tex.py").write_text("", encoding="utf-8")
        assert config.epub_to_tex_script() is None          # 无 epub_to_tex.py
        (tools / "epub_to_tex.py").write_text("", encoding="utf-8")
        assert config.epub_to_tex_script() == tools / "epub_to_tex.py"
