"""生成应用图标 assets/workstation.ico（可重跑：改参数后重跑本脚本即可）。

设计：应用主色蓝（#0b63d8，与界面 accent 亮色一致）圆角方形 + 白色文档
（右上折角）+ 向下箭头（处理/转换）。16/24px 帧省略箭头保证小尺寸可辨。

实现：1024px 超采样绘制，各尺寸 LANCZOS 缩放后手写 ICO 打包（内嵌 PNG 帧，
Vista+ 支持）——不走 Pillow 的 ICO 内部缩放，质量完全可控。
另输出 tmp/icon-preview.png（白底/深底两行对比）供人工检查。

用法：.venv\\Scripts\\python.exe tools\\make-icon.py
"""
from __future__ import annotations

import io
import struct
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
ICON_PATH = ROOT / "assets" / "workstation.ico"
PREVIEW_PATH = ROOT / "tmp" / "icon-preview.png"

S = 1024  # 超采样画布
BLUE = (11, 99, 216, 255)     # #0b63d8
WHITE = (255, 255, 255, 255)
FOLD = (144, 185, 233, 255)   # 折页背面（白蓝混色）
SIZES = [256, 128, 64, 48, 32, 24, 16]


def render(size: int) -> Image.Image:
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    # 圆角方形底
    d.rounded_rectangle((0, 0, S - 1, S - 1), radius=220, fill=BLUE)

    # 文档主体
    dl, dt, dr, db = 292, 200, 732, 880
    d.rounded_rectangle((dl, dt, dr, db), radius=40, fill=WHITE)

    # 右上折角：蓝三角切掉纸角 + 浅色折页三角
    fold = 170
    d.polygon([(dr - fold, dt), (dr, dt), (dr, dt + fold)], fill=BLUE)
    d.polygon([(dr - fold, dt), (dr, dt + fold), (dr - fold, dt + fold)], fill=FOLD)

    # 向下箭头（小尺寸省略，避免糊成一团）
    if size >= 32:
        d.rounded_rectangle((476, 400, 548, 580), radius=12, fill=BLUE)
        d.polygon([(398, 580), (626, 580), (512, 738)], fill=BLUE)

    return img.resize((size, size), Image.LANCZOS)


def build_ico(frames: list[tuple[int, Image.Image]]) -> bytes:
    """手写 ICO：每帧一张 PNG（Vista+ 支持），字节级质量可控。"""
    pngs = []
    for size, im in frames:
        buf = io.BytesIO()
        im.save(buf, format="PNG")
        pngs.append((size, buf.getvalue()))

    header = struct.pack("<HHH", 0, 1, len(pngs))  # reserved, type=icon, count
    entries = b""
    offset = 6 + 16 * len(pngs)
    for size, data in pngs:
        w = 0 if size >= 256 else size  # ICO 约定：256 记作 0
        entries += struct.pack("<BBBBHHII", w, w, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
    return header + entries + b"".join(data for _, data in pngs)


def build_preview(frames: list[tuple[int, Image.Image]]) -> Image.Image:
    """白底 + 深底两行、底部对齐的对比预览。"""
    pad, gap = 28, 24
    width = pad * 2 + sum(im.width for _, im in frames) + gap * (len(frames) - 1)
    row_h = max(im.height for _, im in frames)
    height = pad * 3 + row_h * 2
    canvas = Image.new("RGB", (width, height), (250, 250, 250))
    dark = Image.new("RGB", (width, row_h + pad * 2), (32, 32, 32))
    canvas.paste(dark, (0, row_h + pad * 2))

    x = pad
    for _, im in frames:
        canvas.paste(im, (x, pad + row_h - im.height), im)
        canvas.paste(im, (x, row_h + pad * 2 + pad + row_h - im.height), im)
        x += im.width + gap
    return canvas


def main() -> None:
    frames = [(s, render(s)) for s in SIZES]
    ICON_PATH.parent.mkdir(parents=True, exist_ok=True)
    ICON_PATH.write_bytes(build_ico(frames))
    PREVIEW_PATH.parent.mkdir(parents=True, exist_ok=True)
    build_preview(frames).save(PREVIEW_PATH)
    print(f"图标已生成: {ICON_PATH}（{len(SIZES)} 个尺寸，{ICON_PATH.stat().st_size} 字节）")
    print(f"预览图: {PREVIEW_PATH}")


if __name__ == "__main__":
    main()
