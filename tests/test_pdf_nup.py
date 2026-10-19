"""缩印线单元测试：进度锚点 / 完成行解析 / 版式映射 / API 参数校验 / 配置探测。

不启动服务、不跑缩印——只测纯函数与参数校验；端到端见 tools/e2e_nup.py。
"""
from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import HTTPException

from app import config
from app.engines import pdf_nup
from app.routes.api import CreateTaskPayload, _validate_nup_params


class TestMatchLine:
    """工具 stdout 锚点 → (percent, stage)。"""

    def test_open_line(self):
        hit = pdf_nup._match_line(
            "[nup] 打开 课件.pdf：58 页，每面 2×3（行优先）→ 10 面")
        assert hit == (pdf_nup._P_OPEN, "缩印：58 页 → 10 面")

    def test_sheet_line_linear(self):
        pct, stage = pdf_nup._match_line("[3/10] 拼装第 3 面")
        assert pct == pdf_nup._P_LO + int(
            (pdf_nup._P_HI - pdf_nup._P_LO) * 3 / 10)
        assert "3/10" in stage

    def test_sheet_bounds(self):
        pct_first, _ = pdf_nup._match_line("[1/4] 拼装第 1 面")
        pct_last, _ = pdf_nup._match_line("[4/4] 拼装第 4 面")
        assert pct_first == pdf_nup._P_LO + 16  # int(66/4)
        assert pct_last == pdf_nup._P_HI

    def test_done_line(self):
        pct, stage = pdf_nup._match_line(
            "[nup] 完成 → D:\\x\\课件_nup6.pdf（58 页 → 10 面，1.2s）")
        assert pct == pdf_nup.PROGRESS_CAP
        assert stage == "缩印完成"

    def test_unrelated_lines_none(self):
        assert pdf_nup._match_line("[nup] 失败：PDF 已加密") is None
        assert pdf_nup._match_line("普通噪声行") is None

    def test_progress_ordering_and_cap(self):
        # 分段必须单调、封顶 PROGRESS_CAP（只有 done 才是 100）
        assert (pdf_nup._P_START < pdf_nup._P_OPEN
                < pdf_nup._P_LO < pdf_nup._P_HI < pdf_nup.PROGRESS_CAP)
        assert pdf_nup.PROGRESS_CAP == 88

    def test_done_re_extracts_summary(self):
        m = pdf_nup._DONE_RE.search(
            "[nup] 完成 → D:\\x\\课件_nup6.pdf（58 页 → 10 面，1.2s）")
        assert m is not None
        assert Path(m.group(1)).name == "课件_nup6.pdf"
        assert (m.group(2), m.group(3), m.group(4)) == ("58", "10", "1.2")


class TestFriendlyError:
    def test_encrypted_readable(self):
        msg = pdf_nup._friendly_error(1, ["[nup] 失败：PDF 已加密，请先用无密码版本"])
        assert "已加密" in msg

    def test_other_keeps_tail(self):
        msg = pdf_nup._friendly_error(3, ["[nup] 失败：something broke"])
        assert "退出码 3" in msg
        assert "something broke" in msg


class TestLayouts:
    """每面页数 → (列, 行) 映射（与 pdf_nup.py 工具的 --cols/--rows 对齐）。"""

    def test_layout_table(self):
        assert pdf_nup.LAYOUTS == {2: (1, 2), 4: (2, 2), 6: (2, 3)}
        assert pdf_nup.DEFAULT_PER_SHEET == 6


class TestValidateNupParams:
    def _payload(self, **kw):
        return CreateTaskPayload(input_path="x.pdf", kind="nup", **kw)

    def test_pdf_ok_default_six_per_sheet_no_frame(self):
        assert _validate_nup_params(self._payload(), Path("x.pdf")) == {
            "per_sheet": 6, "cols": 2, "rows": 3, "frame": False}

    def test_per_sheet_two_maps_1x2(self):
        got = _validate_nup_params(self._payload(per_sheet=2), Path("x.pdf"))
        assert (got["per_sheet"], got["cols"], got["rows"]) == (2, 1, 2)

    def test_per_sheet_four_maps_2x2(self):
        got = _validate_nup_params(self._payload(per_sheet=4), Path("x.pdf"))
        assert (got["per_sheet"], got["cols"], got["rows"]) == (4, 2, 2)

    def test_bad_per_sheet_400(self):
        with pytest.raises(HTTPException) as ei:
            _validate_nup_params(self._payload(per_sheet=3), Path("x.pdf"))
        assert ei.value.status_code == 400
        assert "2 / 4 / 6" in ei.value.detail

    def test_frame_true_passthrough(self):
        got = _validate_nup_params(self._payload(frame=True), Path("x.pdf"))
        assert got["frame"] is True

    def test_non_pdf_suffix_400(self):
        with pytest.raises(HTTPException) as ei:
            _validate_nup_params(self._payload(), Path("x.epub"))
        assert ei.value.status_code == 400


class TestConfigProbe:
    def test_nup_probe_follows_repo_layout(self, tmp_path, monkeypatch):
        monkeypatch.setenv("WORKSTATION_SCAN2TEX_DIR", str(tmp_path))
        assert config.nup_script() is None                 # 空目录
        tools = tmp_path / "工具"
        tools.mkdir()
        (tools / "json_to_tex.py").write_text("", encoding="utf-8")
        assert config.nup_script() is None                 # 无 pdf_nup.py
        (tools / "pdf_nup.py").write_text("", encoding="utf-8")
        assert config.nup_script() == tools / "pdf_nup.py"
