"""输出习惯后处理测试：行内公式 displaystyle / 微分 d 用 \\mathrm。"""
from __future__ import annotations

from app.engines.math_style import style_markdown


def test_inline_dollar_gets_displaystyle():
    assert style_markdown("$x+y$") == "$\\displaystyle x+y$"


def test_existing_displaystyle_not_duplicated():
    assert style_markdown("$\\displaystyle x$") == "$\\displaystyle x$"


def test_display_math_does_not_get_displaystyle():
    assert style_markdown("$$x+y$$") == "$$x+y$$"


def test_backslash_delimiters():
    assert style_markdown("\\(x\\)") == "\\(\\displaystyle x\\)"
    assert style_markdown("\\[x\\]") == "\\[x\\]"


def test_differential_compact():
    assert style_markdown("$dy/dx$") == \
        "$\\displaystyle \\mathrm{d}y/\\mathrm{d}x$"


def test_differential_with_spaces():
    assert style_markdown("$d x + d y$") == \
        "$\\displaystyle \\mathrm{d} x + \\mathrm{d} y$"


def test_differential_in_fraction():
    assert style_markdown("$\\frac{d y}{d x}$") == \
        "$\\displaystyle \\frac{\\mathrm{d} y}{\\mathrm{d} x}$"
    assert style_markdown("$\\frac{d}{d x}$") == \
        "$\\displaystyle \\frac{\\mathrm{d}}{\\mathrm{d} x}$"
    assert style_markdown("$\\dfrac{d y}{d x}$") == \
        "$\\displaystyle \\dfrac{\\mathrm{d} y}{\\mathrm{d} x}$"


def test_differential_superscript_and_greek():
    assert style_markdown("$d^2 y$") == "$\\displaystyle \\mathrm{d}^2 y$"
    assert style_markdown("$d\\theta$") == \
        "$\\displaystyle \\mathrm{d}\\theta$"


def test_commands_and_literal_text_untouched():
    md = ("$\\delta + \\dot{x} + \\partial y + \\mathrm{d}x + "
          "\\text{day} + \\begin{dcases} a \\end{dcases}$")
    out = style_markdown(md)
    assert "\\delta" in out
    assert "\\dot{x}" in out
    assert "\\partial y" in out
    assert "\\mathrm{d}x" in out          # 已经规范过，不重复包裹
    assert "\\text{day}" in out
    assert "\\begin{dcases}" in out
    assert out.count("\\mathrm{d}") == 1


def test_variable_d_not_converted():
    assert style_markdown("$a+b=d$") == "$\\displaystyle a+b=d$"
    assert style_markdown("$f(d)$") == "$\\displaystyle f(d)$"
    assert style_markdown("$d$") == "$\\displaystyle d$"
    assert style_markdown("$x_{d}$") == "$\\displaystyle x_{d}$"


def test_display_math_differential():
    assert style_markdown("$$\\frac{d y}{d x}$$") == \
        "$$\\frac{\\mathrm{d} y}{\\mathrm{d} x}$$"


def test_code_untouched():
    md = "```python\n$dx$  # 注释\n```\n\n`$dy$` 行内代码"
    assert style_markdown(md) == md


def test_fence_inside_text():
    md = "前 $dx$\n\n```\n$dy$\n```\n\n后 $dz$"
    out = style_markdown(md)
    assert "$\\displaystyle \\mathrm{d}x$" in out
    assert "$dy$" in out
    assert "$\\displaystyle \\mathrm{d}z$" in out


def test_prices_are_not_math():
    md = "价格 $5 和 $10，共 $15"
    assert style_markdown(md) == md


def test_text_outside_math_untouched():
    md = "普通文本 d x 不应该改"
    assert style_markdown(md) == md


def test_unclosed_math_left_alone():
    assert style_markdown("$dx 未闭合") == "$dx 未闭合"
