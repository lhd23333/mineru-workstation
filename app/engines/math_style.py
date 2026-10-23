"""输出习惯后处理：把识别结果整理成用户的固定排版习惯。

习惯清单（后续可继续追加）：
1. 行内公式统一加 ``\\displaystyle``（``$...$`` 与 ``\\(...\\)``；``$$`` 与 ``\\[...\\]``
   本身就是显示公式，不加）。
2. 数学段内的微分 d 统一写成 ``\\mathrm{d}``（``dx``、``d x``、``dy/dx``、
   ``\\frac{d y}{d x}`` 等）。

只在数学段内操作；围栏代码块与行内代码原样保留。规则偏保守——宁可漏改，
不把变量 d、命令名（``\\delta`` / ``\\dot``）或文本参数（``\\text{...}``）改坏。
"""
from __future__ import annotations

import re

_FENCE_OPEN_RE = re.compile(r"^[ \t]*(`{3,}|~{3,})")
_CODE_SPAN_RE = re.compile(r"(`+)([^\n]*?)\1")
_DISPLAYSTYLE_RE = re.compile(r"^\s*\\displaystyle\b")
_FRAC_D_RE = re.compile(r"(\\(?:d|t)?frac\s*)\{d\}")

# 这些命令的参数是文本/结构名，整体原样跳过（否则 \begin{dcases} 里的 d 会被误改）
_LITERAL_ARG_COMMANDS = {
    "text", "textrm", "textbf", "textit", "textsf", "texttt",
    "mathrm", "mathbf", "mathit", "mathsf", "mathtt",
    "operatorname", "mbox", "hbox", "label", "tag", "color",
    "url", "href", "begin", "end",
}

# d 后面允许出现的"微分算子操作数"起始字符：字母、命令、上下标、除号
_D_OPERAND_CHARS = set("/^_")


def style_markdown(md: str) -> str:
    """对整篇 Markdown 应用输出习惯；代码块内容不动。"""
    return "".join(
        segment if is_code else _style_text(segment)
        for segment, is_code in _iter_segments(md or ""))


def _iter_segments(md: str):
    """按围栏代码块切段，产出 (文本, 是否代码块)。"""
    buf: list[str] = []
    fence: tuple[str, int] | None = None
    for line in md.splitlines(keepends=True):
        if fence is None:
            match = _FENCE_OPEN_RE.match(line)
            if match:
                if buf:
                    yield "".join(buf), False
                    buf = []
                marker = match.group(1)
                fence = (marker[0], len(marker))
                buf.append(line)
            else:
                buf.append(line)
            continue
        buf.append(line)
        stripped = line.strip()
        if (stripped and stripped[0] == fence[0]
                and len(stripped) >= fence[1]
                and set(stripped) == {fence[0]}):
            yield "".join(buf), True
            buf = []
            fence = None
    if buf:
        yield "".join(buf), fence is not None


def _style_text(text: str) -> str:
    """处理代码块之外的正文：识别行内代码与四种数学定界符。"""
    out: list[str] = []
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch == "\\":
            nxt = text[i + 1] if i + 1 < n else ""
            if nxt == "(":
                end = _find_inline_end(text, i + 2, "\\)", allow_newline=False)
                if end != -1:
                    body = text[i + 2:end]
                    out.append("\\(" + _inline_math(body) + "\\)")
                    i = end + 2
                    continue
            if nxt == "[":
                end = _find_inline_end(text, i + 2, "\\]", allow_newline=True)
                if end != -1:
                    body = text[i + 2:end]
                    out.append("\\[" + _style_math(body) + "\\]")
                    i = end + 2
                    continue
            out.append(ch)
            if i + 1 < n:
                out.append(text[i + 1])
                i += 2
            else:
                i += 1
            continue
        if ch == "`":
            match = _CODE_SPAN_RE.match(text, i)
            if match:
                out.append(match.group(0))
                i = match.end()
                continue
            out.append(ch)
            i += 1
            continue
        if ch == "$":
            if text.startswith("$$", i):
                end = _find_inline_end(text, i + 2, "$$", allow_newline=True)
                if end != -1:
                    out.append("$$" + _style_math(text[i + 2:end]) + "$$")
                    i = end + 2
                    continue
                out.append(ch)
                i += 1
                continue
            if i + 1 < n and not text[i + 1].isspace() and text[i + 1] != "$":
                end = _find_dollar_close(text, i + 1)
                if end != -1:
                    out.append("$" + _inline_math(text[i + 1:end]) + "$")
                    i = end + 1
                    continue
            out.append(ch)
            i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _find_inline_end(text: str, start: int, marker: str, *,
                      allow_newline: bool) -> int:
    """找未转义的结束定界符；行内公式不跨行，显示公式可跨行。"""
    j = start
    while j < len(text):
        if text[j] == "\\" and not text.startswith(marker, j):
            j += 2
            continue
        if text.startswith(marker, j):
            return j
        if text[j] == "\n" and not allow_newline:
            return -1
        j += 1
    return -1


def _find_dollar_close(text: str, start: int) -> int:
    """找行内 $ 的结束位置（Pandoc 规则：后面紧跟数字的 $ 不算结束）。"""
    j = start
    while j < len(text):
        ch = text[j]
        if ch == "\\":
            j += 2
            continue
        if ch == "\n":
            return -1
        if ch == "$" and not (j + 1 < len(text) and text[j + 1].isdigit()):
            return j
        j += 1
    return -1


def _inline_math(body: str) -> str:
    """行内公式：先加 \\displaystyle，再做数学段内的习惯替换。"""
    if not body.strip():
        return body
    styled = _style_math(body)
    if _DISPLAYSTYLE_RE.match(styled):
        return styled
    return "\\displaystyle " + styled.lstrip()


def _style_math(body: str) -> str:
    """数学段内部：微分 d → \\mathrm{d}（不处理定界符与 displaystyle）。"""
    out: list[str] = []
    i, n = 0, len(body)
    prev = ""
    while i < n:
        ch = body[i]
        if ch == "\\":
            i = _copy_command(body, i, out)
            prev = "\\"
            continue
        if ch == "d" and not (prev.isalnum() or prev == "\\"):
            nxt = _next_nonspace(body, i + 1)
            if _is_differential(nxt, prev):
                out.append("\\mathrm{d}")
                prev = "d"
                i += 1
                continue
        out.append(ch)
        prev = ch
        i += 1
    return _FRAC_D_RE.sub(r"\1{\\mathrm{d}}", "".join(out))


def _copy_command(body: str, start: int, out: list[str]) -> int:
    """复制一个命令（含文字类命令的 [..] / {..} 参数），返回新下标。"""
    n = len(body)
    j = start + 1
    if j >= n:
        out.append("\\")
        return j
    if not body[j].isalpha():          # 控制符号：\{ \, \\ 等
        out.append(body[start:j + 1])
        return j + 1
    while j < n and body[j].isalpha():
        j += 1
    if j < n and body[j] == "*":
        j += 1
    name = body[start + 1:j]
    out.append(body[start:j])
    if name not in _LITERAL_ARG_COMMANDS:
        return j
    # 参数整体原样复制：可选空格 + [..] + {..}（花括号按配平处理）
    while j < n and body[j].isspace():
        out.append(body[j])
        j += 1
    if j < n and body[j] == "[":
        j = _copy_balanced(body, j, out, "[", "]")
    if j < n and body[j] == "{":
        j = _copy_balanced(body, j, out, "{", "}")
    return j


def _copy_balanced(body: str, start: int, out: list[str],
                   open_ch: str, close_ch: str) -> int:
    depth = 0
    j = start
    while j < len(body):
        ch = body[j]
        out.append(ch)
        j += 1
        if ch == "\\" and j < len(body):
            out.append(body[j])
            j += 1
            continue
        if ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                break
    return j


def _next_nonspace(text: str, start: int) -> str:
    j = start
    while j < len(text) and text[j].isspace():
        j += 1
    return text[j] if j < len(text) else ""


def _is_differential(nxt: str, prev: str) -> bool:
    """d 后面像不像一个微分操作数。保守判定，见模块说明。"""
    if not nxt:
        return False
    if nxt.isalpha():
        return True
    if nxt == "\\":                    # d\theta / d\,x
        return True
    if nxt in _D_OPERAND_CHARS:        # d^2 y / d_x / d/dt
        return True
    return False
