# -*- coding: utf-8 -*-
"""_layout_scan.py — 用像素精确量门户两栏的卡片边界（★不依赖识图模型）。

背景：vision_detect / vision_glance 对同一张截图给出的卡片框会漂移（同一张图两次
测得"市场择时"卡片高 522px 与 946px，还漏掉/错标卡片）⇒ 版式结论只能当线索。
卡片底色是**纯色** `#131316`（app.css `.v2-card{background:#131316}`），页面底色
`#0a0a0b`，相差 9 个灰阶 ⇒ 可以逐行统计"等于卡底"的像素占比，占比 > 0.5 的行属于
卡片内部，连续行段即卡片的垂直区间。这是像素级事实。

用法：
    .venv\\Scripts\\python.exe -X utf8 _layout_scan.py _v_full4.png
    .venv\\Scripts\\python.exe -X utf8 _layout_scan.py _v_full3.png _v_full4.png   # 对比
"""
import sys

import numpy as np
from PIL import Image

CARD = np.array([0x13, 0x13, 0x16])
COLS = {"左列": (300, 945), "右列": (975, 1395)}
MERGE_GAP = 6      # 卡片内的分割线/表头会把连续段切断几行 ⇒ 间隔 ≤6px 视为同一张卡
MIN_H = 12         # 高度 <12px 的段不是卡片


def bands(path):
    a = np.asarray(Image.open(path).convert("RGB")).astype(np.int16)
    res = {}
    for name, (x1, x2) in COLS.items():
        strip = a[:, x1:x2, :]
        # ★实测：本机 msedge 截图存在 1~5 级色偏（卡底 #131316 渲染成 (18,18,21)/(23,23,28)），
        #   精确匹配会 0 命中。改为"非页面底色"判据：页面底 #0a0a0b 的 max 通道 = 11，
        #   卡底（含卡内文字/分割线/浅色行）max ≥ 14 ⇒ 逐行统计 max≥14 的占比，>0.5 即卡片内部行。
        hit = (strip.max(axis=2) >= 14).mean(axis=1)
        on = hit > 0.5
        runs, start = [], None
        for y, v in enumerate(on):
            if v and start is None:
                start = y
            elif not v and start is not None:
                runs.append([start, y - 1])
                start = None
        if start is not None:
            runs.append([start, len(on) - 1])
        # 合并被分割线切开的相邻段
        merged = []
        for r in runs:
            if merged and r[0] - merged[-1][1] <= MERGE_GAP:
                merged[-1][1] = r[1]
            else:
                merged.append(r)
        res[name] = [(s, e) for s, e in merged if e - s + 1 >= MIN_H]
    return res, a.shape[0], a.shape[1]


for p in sys.argv[1:]:
    bs, h, w = bands(p)
    print("=== %s  (%dx%d) ===" % (p, w, h))
    ends = {}
    for name, runs in bs.items():
        if not runs:
            print("  %s: 未检出卡片" % name)
            continue
        top, bot = runs[0][0], runs[-1][1]
        ends[name] = (top, bot)
        print("  %s: 首卡 y=%d  末卡 y=%d  跨度 %dpx  卡片段 %d 个" % (name, top, bot, bot - top, len(runs)))
        for s, e in runs:
            print("      y %4d → %4d   h=%3d" % (s, e, e - s + 1))
    if len(ends) == 2:
        (lt, lb), (rt, rb) = ends["左列"], ends["右列"]
        print("  ▶ 两栏底部差 = %dpx（左 %d / 右 %d）；顶部差 = %dpx" % (abs(lb - rb), lb, rb, abs(lt - rt)))
    print("")
