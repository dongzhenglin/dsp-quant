# -*- coding: utf-8 -*-
r"""scripts/gen_config_inventory.py — 生成 config/README.md 的「配置逐份说明」表（R265 固化）。

★为什么固化：R263 的表是**一次性脚本**生成的 ⇒ 新增配置后会过期；R264 加了守卫 B4 校验新鲜度。
  ★两者合起来才是"生成 + 校验"闭环（★符合 validation/README.md 第 11 条三层验证）。

用法：
    python scripts/gen_config_inventory.py          # 只打印（dry-run）
    python scripts/gen_config_inventory.py --apply  # 写回 config/README.md

★幂等：同一状态重复运行输出一致（★本脚本自身不引入时间戳）。
r"""
import argparse
import io
import re
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
CFG = BASE / "config"
RM = CFG / "README.md"
HDR = "## 五、"
COL = "| 配置文件 | 模板 | 说明（取自文件首注释） |"


def find_example(p):
    for cand in (p.stem + ".example", p.name + ".example"):
        if (CFG / cand).exists():
            return cand
    return ""


def pick_desc(p):
    try:
        for line in p.read_text(encoding="utf-8", errors="ignore").splitlines()[:4]:
            t = line.strip()
            if not t.startswith("#"):
                continue
            t = t.lstrip("# ").strip().strip("= ").strip()
            if len(t) >= 4 and re.search(r"[\u4e00-\u9fffA-Za-z]", t):
                return t
    except Exception:
        pass
    return ""


def build_table():
    rows = []
    for p in sorted(CFG.glob("*.yaml")):
        ex = find_example(p)
        d = pick_desc(p) or "（无内联说明）"
        rows.append("| `" + p.name + "` | " + (ex if ex else "**缺失**") + " | " + d[:68] + " |")
    blk = [HDR + "配置逐份说明（★自动生成，勿手改；生成器 scripts/gen_config_inventory.py）",
           "",
           "> ★**生成方式**：从每份 `.yaml` 前 3~4 行注释中**首个含文字的 `#` 行**提取说明（★跳过 `===` 分隔线）；模板列依次尝试 `<名>.example` 与 `<名>.yaml.example`。",
           "> ★**新鲜度由守卫校验**：`validation/test_config_inventory.py` 的 **B4** 要求本表所列集合 == 实际 `config/*.yaml` 集合（★双向）。",
           "",
           COL,
           "|---|---|---|"]
    blk.extend(rows)
    return chr(10).join(blk) + chr(10)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="写回 config/README.md")
    a = ap.parse_args()
    tbl = build_table()
    old = io.open(RM, encoding="utf-8").read() if RM.exists() else ""
    i = old.find(HDR)
    new = (old[:i].rstrip() + chr(10) if i > 0 else old.rstrip() + chr(10)) + chr(10) + tbl
    n = len([1 for l in tbl.splitlines() if l.startswith("| `")])
    print("生成表：%d 行 ｜ 与原内容相同 = %s" % (n, new == old))
    if a.apply:
        io.open(RM, "w", encoding="utf-8", newline="").write(new)
        print("已写回：" + str(RM))
    else:
        print("（dry-run，未写盘；加 --apply 生效）")


if __name__ == "__main__":
    main()