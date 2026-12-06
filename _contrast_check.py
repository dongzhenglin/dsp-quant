# -*- coding: utf-8 -*-
"""摘要条（.v2-summary）文字/底色对比度核算 —— WCAG 2.1 相对亮度公式。

用法（可复跑）:
    python -X utf8 _contrast_check.py

背景: 用户报「门户 - 摘要条『最新完整交易日… · 数据源 11 项 · 1 项滞后 · 今日要点 5 条 · 2 条待处理』
      显示不清晰，底色与文字颜色相近，请调整」。
      本脚本用数字证实【修前】对比不足、【修后】达标（正文小字按 WCAG AA 阈值 4.5:1）。

口径: 半透明色一律按 alpha 合成到**最不利**的渐变端点上（紫渐变三端点全算，取最低值）。
"""


def _lin(c):
    c = c / 255.0
    return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4


def lum(rgb):
    r, g, b = [_lin(x) for x in rgb]
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def ratio(fg, bg):
    a, b = lum(fg), lum(bg)
    hi, lo = max(a, b), min(a, b)
    return (hi + 0.05) / (lo + 0.05)


def over(fg, alpha, bg):
    """把 fg 以 alpha 合成到 bg 上（返回合成后的实色）。"""
    return tuple(round(fg[i] * alpha + bg[i] * (1 - alpha)) for i in range(3))


def hx(t):
    return "#%02x%02x%02x" % t


GRAD_OLD = [("#5e6ad2", (0x5E, 0x6A, 0xD2)), ("#6b5cd2", (0x6B, 0x5C, 0xD2)), ("#8b5cf6", (0x8B, 0x5C, 0xF6))]
GRAD_NEW = [("#4a52c8", (0x4A, 0x52, 0xC8)), ("#5b46c4", (0x5B, 0x46, 0xC4)), ("#7346da", (0x73, 0x46, 0xDA))]
WHITE = (255, 255, 255)
MUTED = (0xA1, 0xA1, 0xAA)
NAVY2 = (0x5E, 0x6A, 0xD2)      # var(--navy2)  ★名字叫 navy，值其实是紫色
GOLD = (0xF2, 0xC9, 0x4C)
GREEN = (0x4A, 0xDE, 0x80)

rows = []

# ---------------- 修前（原渐变 #5e6ad2/#6b5cd2/#8b5cf6） ----------------
for nm, bg in GRAD_OLD:
    rows.append(("修前", "数据日语义 文字色 var(--navy2)=#5e6ad2（无透明度）", NAVY2, bg, None))
    rows.append(("修前", "其余小字 .mini：灰 #a1a1aa + opacity .8", MUTED, bg, 0.8))
    rows.append(("修前", "「N 项滞后」金色小字 var(--gold)=#f2c94c", GOLD, bg, None))

# ---------------- 修后（压深渐变 #4a52c8/#5b46c4/#7346da + 胶囊化） ----------------
for nm, bg in GRAD_NEW:
    rows.append(("修后", "小字 .mini：rgba(255,255,255,.95)", WHITE, bg, 0.95))
    rows.append(("修后", "中性胶囊（盘前/盘中）：rgba(0,0,0,.26) 底 + #fff 字",
                 WHITE, over((0, 0, 0), 0.26, bg), None))
    rows.append(("修后", "绿胶囊 .sm-ok / b.sm-hi-ok：实心 #4ade80 底 + #06281a 字",
                 (0x06, 0x28, 0x1A), GREEN, None))
    rows.append(("修后", "金胶囊 .sm-late / b.sm-hi-warn：实心 #f2c94c 底 + #3a2a00 字",
                 (0x3A, 0x2A, 0x00), GOLD, None))

print("=" * 108)
print("摘要条对比度核算（WCAG 2.1，正文小字阈值 4.5:1）—— 每个色对在紫渐变三端点上各算一次，取最低值")
print("=" * 108)
print(f"{'阶段':<6}{'元素':<52}{'最低对比度':>12}  {'判定':<8}  最低出现在")
print("-" * 108)

worst = {}
for stage in ("修前", "修后"):
    agg = {}
    for st, label, fg, bg, alpha in rows:
        if st != stage:
            continue
        eff_fg = over(fg, alpha, bg) if alpha else fg
        r = ratio(eff_fg, bg)
        prev = agg.get(label)
        if prev is None or r < prev[0]:
            agg[label] = (r, bg)
    for label, (r, bg) in agg.items():
        verdict = "达标 ✓" if r >= 4.5 else ("大字勉强" if r >= 3.0 else "★不达标")
        print(f"{stage:<6}{label:<52}{r:>11.2f}:1  {verdict:<8}  bg={hx(bg)}")
        worst[stage] = min(worst.get(stage, 99), r)
    print("-" * 108)

print(f"★ 修前最差 {worst.get('修前', 0):.2f}:1 → 修后最差 {worst.get('修后', 0):.2f}:1"
      f"（正文阈值 4.5:1 ⇒ {'修后全部达标' if worst.get('修后', 0) >= 4.5 else '仍有不足'}）")

# ---------------- 渐变端点选型：让纯白小字也 ≥4.5:1 ----------------
print()
print("=" * 108)
print("渐变端点选型（目标：#fff 小字在渐变**最亮端点**也 ≥4.5:1 ⇒ 端点相对亮度需 ≤ 0.1833）")
print("=" * 108)
CAND = ["#8b5cf6", "#7c4fe0", "#7346da", "#6d3fd0", "#6740cc", "#5e6ad2", "#5b46c4", "#4a52c8", "#4a3fb0"]
for c in CAND:
    rgb = tuple(int(c[i:i + 2], 16) for i in (1, 3, 5))
    print(f"  {c}  L={lum(rgb):.4f}  #fff 对比 = {ratio(WHITE, rgb):.2f}:1  "
          f"{'✓ 达标' if ratio(WHITE, rgb) >= 4.5 else '✗ 不足'}")

