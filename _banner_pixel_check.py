# -*- coding: utf-8 -*-
"""摘要条「渲染后像素」对比度实测 —— 从截图里真的量一遍，不只看 CSS 声明。

用法（可复跑）:
    python -X utf8 _banner_pixel_check.py _portal_fix_after.png      # 修前（旧渐变 + 灰/紫同色文字）
    python -X utf8 _banner_pixel_check.py _portal_banner_after.png   # 修后（压深渐变 + 白字/胶囊）

做法:
 1) 在 y∈[0,400] 里找「紫色横幅带」= 该行 >35% 像素满足 B>R 且 B>110 且 R>50 的连续行；
 2) 取带顶+3px 这一行（在 14px 内边距里、无文字）横向采样 5 点 → 横幅底色；
 3) 带内取最亮/最暗像素 → 文字与胶囊底的实际颜色；
 4) 用 WCAG 2.1 公式算实际对比度（每个采样底色的最低值）。
"""

import sys

import numpy as np
from PIL import Image


def _lin(c):
    c = c / 255.0
    return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4


def lum(rgb):
    r, g, b = [_lin(float(x)) for x in rgb[:3]]
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def ratio(a, b):
    la, lb = lum(a), lum(b)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


def main(path):
    im = Image.open(path).convert("RGB")
    a = np.asarray(im).astype(np.int16)
    h, w, _ = a.shape
    R, G, B = a[:, :, 0], a[:, :, 1], a[:, :, 2]
    purple = (B > R) & (B > 110) & (R > 50) & (G < B)
    top = min(400, h)
    rows = [y for y in range(top) if purple[y].mean() > 0.35]
    if not rows:
        print(f"{path}: 未找到紫色横幅带（y<{top}）")
        return
    y0, y1 = min(rows), max(rows)
    band = a[y0:y1 + 1]
    print(f"文件 {path}  尺寸 {w}x{h}")
    print(f"横幅带 y={y0}..{y1}（高 {y1 - y0 + 1}px）")

    sample_y = min(y0 + 3, y1)
    # 采样点必须落在横幅**本体**内：x<~8% 是 wraper 左留白、x>~96% 是圆角外页面底
    xs = [int(w * f) for f in (0.10, 0.30, 0.50, 0.70, 0.90)]
    bgs = [tuple(a[sample_y, x]) for x in xs]
    print(f"底色采样 y={sample_y}: " + "  ".join(
        f"x={x} #{c[0]:02x}{c[1]:02x}{c[2]:02x}(L={lum(c):.3f})" for x, c in zip(xs, bgs)))

    L = np.array([[lum(p) for p in row] for row in band])
    flat = band.reshape(-1, 3)
    lf = L.reshape(-1)
    o = np.argsort(lf)
    bright = tuple(flat[o[-1]])
    dark = tuple(flat[o[0]])
    p99 = tuple(flat[o[int(len(o) * 0.99)]])
    p01 = tuple(flat[o[int(len(o) * 0.01)]])
    print(f"带内最亮像素 #{bright[0]:02x}{bright[1]:02x}{bright[2]:02x} (L={lf[o[-1]]:.3f})"
          f" / 99 分位 #{p99[0]:02x}{p99[1]:02x}{p99[2]:02x}")
    print(f"带内最暗像素 #{dark[0]:02x}{dark[1]:02x}{dark[2]:02x} (L={lf[o[0]]:.3f})"
          f" / 1 分位 #{p01[0]:02x}{p01[1]:02x}{p01[2]:02x}")

    rb = [ratio(bright, c) for c in bgs]
    rd = [ratio(dark, c) for c in bgs]
    print(f"最亮像素 vs 底色(5 点) 对比: " + " ".join(f"{r:.2f}" for r in rb) + f"   → 最低 {min(rb):.2f}:1")
    print(f"最暗像素 vs 底色(5 点) 对比: " + " ".join(f"{r:.2f}" for r in rd) + f"   → 最低 {min(rd):.2f}:1")
    # 文字可读性判据：带内**存在**与底色对比 ≥4.5:1 的像素群（白字 or 深字胶囊），且这些像素占比 >1%
    hi = sum(1 for c in bgs if ratio((255, 255, 255), c) >= 4.5)
    print(f"纯白 #fff 对底色 5 点中达标(≥4.5) 的点数: {hi}/5")


if __name__ == "__main__":
    for p in sys.argv[1:]:
        main(p)
        print("-" * 90)
