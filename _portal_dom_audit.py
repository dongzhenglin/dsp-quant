# -*- coding: utf-8 -*-
"""_portal_dom_audit.py — 对「真实渲染后」的门户 DOM 逐板块体检。

输入：_portal_dom.html（msedge --headless --dump-dom，JS 已执行、接口已回填）
输出：_portal_dom_audit.txt — 每板块渲染文本 + 占位符/异常计数

复跑命令：
  & "C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe" --headless=new ^
    --disable-gpu --virtual-time-budget=15000 --window-size=1440,2400 ^
    --dump-dom "http://127.0.0.1:8787/" > _portal_dom.html
  .venv\\Scripts\\python.exe _portal_dom_audit.py
"""
import re
import sys
from html.parser import HTMLParser

SRC = "_portal_dom.html"
OUT = "_portal_dom_audit.txt"

BLOCKS = [
    ("summary-box", "① 今日摘要条"),
    ("timing-box", "② 市场择时"),
    ("traffic-light-box", "③ 择时趋势"),
    ("wufu-box", "④ 五福轮动"),
    ("kpi-box", "⑤ KPI 卡"),
    ("rt-box", "⑥ 实时行情"),
    ("avgp-box", "⑦ A股平均股价"),
    ("global-rot-box", "⑧ 跨资产防守卡"),
    ("brief-box", "⑨ 今日要点"),
    ("sys-box", "⑩ 系统运行状态"),
    ("api-box", "⑪ API 接口状态"),
    ("chain-cover", "⑬ 互补视图"),
    ("chain-box", "⑫ 决策链"),
]


class TextOf(HTMLParser):
    """收集指定 id 元素内部的文本（含子元素）。"""

    def __init__(self, want):
        super().__init__(convert_charrefs=True)
        self.want = want
        self.depth = None
        self.skip = 0
        self.buf = []
        self.stack = []

    def handle_starttag(self, tag, attrs):
        d = dict(attrs)
        if self.depth is None:
            if d.get("id") in self.want:
                self.depth = 0
                self.stack.append(tag)
                return
        else:
            self.depth += 1
            self.stack.append(tag)
            if tag in ("script", "style"):
                self.skip += 1

    def handle_endtag(self, tag):
        if self.depth is None:
            return
        if tag in ("script", "style") and self.skip:
            self.skip -= 1
        if self.depth == 0:
            self.depth = None
            self.stack = []
            return
        self.depth -= 1

    def handle_data(self, data):
        if self.depth is not None and not self.skip:
            self.buf.append(data)


def extract(html, elid):
    p = TextOf({elid})
    p.feed(html)
    t = "".join(p.buf)
    t = re.sub(r"\s+", " ", t).strip()
    return t


def count_placeholders(html, elid):
    """统计该块内裸占位符（— / 待生成 / 加载中 / undefined / NaN / null / [object）。"""
    t = extract(html, elid)
    pats = {
        "裸破折号 —": len(re.findall(r"—", t)),
        "待生成": t.count("待生成"),
        "加载中": t.count("加载中"),
        "undefined": t.count("undefined"),
        "NaN": t.count("NaN"),
        "null": len(re.findall(r"\bnull\b", t)),
        "[object": t.count("[object"),
        "读取失败": t.count("读取失败"),
        "加载失败": t.count("加载失败"),
        "暂不可用": t.count("暂不可用"),
    }
    return t, {k: v for k, v in pats.items() if v}


def main():
    with open(SRC, encoding="utf-8", errors="replace") as f:
        html = f.read()

    lines = []
    lines.append("门户「渲染后 DOM」板块体检（源：%s）" % SRC)
    lines.append("")
    total_bad = 0
    for elid, name in BLOCKS:
        if 'id="%s"' % elid not in html:
            lines.append("── %-16s [元素不存在于 DOM]" % name)
            total_bad += 1
            continue
        t, bad = count_placeholders(html, elid)
        n = len(t)
        lines.append("── %s  (id=%s, 文本 %d 字)" % (name, elid, n))
        if not n:
            lines.append("    ★ 空块（渲染无内容）")
            total_bad += 1
        else:
            lines.append("    内容: %s" % t[:400])
        if bad:
            lines.append("    ⚠ 异常标记: %s" % bad)
            total_bad += len(bad)
        lines.append("")

    # 结构统计（判断"清爽"的量化代理）
    lines.append("═" * 70)
    lines.append("结构统计（视觉清爽度代理指标）")
    inline = len(re.findall(r'style="', html))
    hexes = {}
    for h in re.findall(r"#[0-9a-fA-F]{6}\b", html):
        hexes[h.lower()] = hexes.get(h.lower(), 0) + 1
    divs = len(re.findall(r"<div\b", html))
    spans = len(re.findall(r"<span\b", html))
    lines.append("  内联 style 数        = %d" % inline)
    lines.append("  <div> / <span> 数    = %d / %d" % (divs, spans))
    lines.append("  不同硬编码色值数     = %d" % len(hexes))
    lines.append("  最高频色值 top8      = %s" % sorted(hexes.items(), key=lambda x: -x[1])[:8])
    body = re.search(r"<body[^>]*>", html)
    lines.append("  <body> 标签          = %s" % (body.group(0) if body else "?"))
    lines.append("")
    lines.append("★ 板块异常标记合计 = %d" % total_bad)

    txt = "\n".join(lines)
    with open(OUT, "w", encoding="utf-8") as f:
        f.write(txt)
    print(txt)


if __name__ == "__main__":
    main()
