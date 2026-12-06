# -*- coding: utf-8 -*-
"""validation/test_ui_menu_flat.py — 侧边栏菜单「二级 → 一级」扁平化 + 两列布局的回归用例

★2026-10-03 用户需求：左侧菜单一列放不下（列下方的项显示不全）→ ① 改两列；②「更多」二级菜单全部提升为一级。

本用例只验证**菜单契约**（后端 /api/ui/menu 的三条路径），不涉及 CSS 像素：
  A. 真实 config/ui_menu.yaml      → main **16** 项（原 15 + 2026-10-04 补入的 `factory`/工厂），more 空
  B. more 非空（旧配置/自定义）    → 以 order+1000 并入 main，排在一级菜单之后；more 仍回空列表
  C. 配置缺失（开源包首启）        → 回落 MENU_DEFAULT，同样 **18** 项一级、more 空
评审团页配置（config/panel_investors.yaml 的 page.menu.group=more）在 A/B 中都必须只出现一次（不重复入菜单）。

★2026-10-04 就地更正（本用例曾因「期望 15 项」而与真实配置不符 → 2 项 FAIL）：
  `config/ui_menu.yaml` 的注释里**本来就**把 `factory` 列为在用图标（icons.js:39 已实现、/factory 页面可访问），
  但**图标清单漏列 factory**；第十六批全量验证把该清单补齐（LOW-11），于是菜单真值由 15 → **16 项**。
  本用例的 expected 必须跟真实配置走 —— 所以同步把 15 改成 16，并把 `factory` 放在它真实的 order 位置
  （实测 orders = [10,20,30,40,50,60,70,75,80,**85**,90,100,110,120,130,140]，factory 位于 factors 与 backtest 之间）。
  ⚠️ 以后凡是**菜单项增减**，这里与 `config/ui_menu.yaml` 的注释都要一起改（配置是真源，用例是契约）。

复跑：D:\\DEEPSEEK\\DSHQuant\\.venv\\Scripts\\python.exe validation\\test_ui_menu_flat.py
"""
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from deck import deck_server as ds  # noqa: E402  （import 无副作用：服务启动在 __main__ 下）

# ★真源 = config/ui_menu.yaml（**18 项**，按 order 升序）；本列表是它的**契约快照**。
# ★2026-12-06：并发会话新增「通达信(tdx, order 78)」与「东方财富(em, order 79)」两页并入了
#   一级菜单（配置是真源），契约快照必须同步 —— 否则本用例会把「配置对了、断言旧了」报成红。
FLAT_IDS = ["portal", "market", "moneyflow", "control", "pitch", "holdings", "execution",
            "monitor", "tdx", "em", "factors", "factory", "backtest", "pitchtrack", "panel",
            "report", "data", "help"]
FLAT_N = len(FLAT_IDS)

fails = []


def check(name, cond, detail=""):
    print(("  [OK]   " if cond else "  [FAIL] ") + name + (("  " + detail) if detail else ""))
    if not cond:
        fails.append(name)


def ids_of(rows):
    return [r["id"] for r in rows]


def main():
    # ── A. 真实配置 ──
    print("A. 真实 config/ui_menu.yaml（二级已提升为一级）")
    r = ds._ui_menu()
    got = ids_of(r["menu"]["main"])
    check("main == %d 项且顺序 = 门户…说明" % FLAT_N, got == FLAT_IDS, "got=%s" % got)
    check("more 为空列表", r["menu"]["more"] == [], "got=%s" % r["menu"]["more"])
    check("menuid 无重复（评审团 panel 只出现一次）", len(got) == len(set(got)))
    check("order 严格递增（一级统一排序）",
          all(r["menu"]["main"][i]["order"] < r["menu"]["main"][i + 1]["order"]
              for i in range(len(r["menu"]["main"]) - 1)),
          "orders=%s" % [x["order"] for x in r["menu"]["main"]])
    check("接口字段 more_label/more_default_open 仍在（旧前端不读缺字段）",
          "more_label" in r and "more_default_open" in r)
    check("每项有 label/icon/url（空 url 会渲染成死链）",
          all(x["label"] and x["url"] and x["url"] != "#" for x in r["menu"]["main"]))

    # ── B. more 非空 → 并入 main ──
    print("B. `more` 非空（旧配置/自定义）→ order+1000 并入 main")
    probe = BASE / "config" / "ui_menu_probe.yaml"
    probe.write_text(
        "version: 1\n"
        "menu:\n"
        "  main:\n"
        "    - {id: portal, label: 门户, icon: home, url: /, order: 10, enabled: true}\n"
        "    - {id: help,   label: 说明, icon: help, url: /help, order: 20, enabled: true}\n"
        "  more:\n"
        "    - {id: report, label: 日报, icon: doc, url: /report, order: 10, enabled: true}\n"
        "    - {id: data,   label: 数据, icon: db,  url: /data,   order: 20, enabled: true}\n"
        "    - {id: off,    label: 关闭, icon: db,  url: /off,    order: 30, enabled: false}\n",
        encoding="utf-8")
    old_name = ds.MENU_CFG_NAME
    try:
        ds.MENU_CFG_NAME = probe.name
        r2 = ds._ui_menu()
        got2 = ids_of(r2["menu"]["main"])
        # panel 不在 probe 的 main/more 里 → 由 panel_investors.yaml(page.menu.group=more) 追加后再并入
        check("more 项并入 main（排在 main 之后）",
              got2[:4] == ["portal", "help", "report", "data"], "got=%s" % got2)
        check("panel 仍只出现一次且位于并入段", got2.count("panel") == 1, "got=%s" % got2)
        check("enabled:false 的 more 项被过滤", "off" not in got2, "got=%s" % got2)
        check("more 回空列表（契约保持）", r2["menu"]["more"] == [], "got=%s" % r2["menu"]["more"])
        orders2 = [x["order"] for x in r2["menu"]["main"]]
        check("并入项 order >= 1000（不插进一级 10~100 之间）",
              min([o for o in orders2 if o >= 1000], default=None) == 1010,
              "orders=%s" % orders2)
        check("order 仍严格递增", orders2 == sorted(orders2) and len(set(orders2)) == len(orders2),
              "orders=%s" % orders2)
    finally:
        ds.MENU_CFG_NAME = old_name
        try:
            probe.unlink()
        except OSError:
            pass

    # ── C. 配置缺失 → MENU_DEFAULT ──
    print("C. 配置缺失（开源包首启）→ MENU_DEFAULT 兜底")
    old_name = ds.MENU_CFG_NAME
    try:
        ds.MENU_CFG_NAME = "ui_menu_absent_probe.yaml"      # 同名 .example 也不存在
        r3 = ds._ui_menu()
        got3 = ids_of(r3["menu"]["main"])
        check("兜底 main == %d 项一级且顺序一致" % FLAT_N, got3 == FLAT_IDS, "got=%s" % got3)
        check("兜底 more 为空列表", r3["menu"]["more"] == [], "got=%s" % r3["menu"]["more"])
        check("兜底带 warning（缺配置可见，不静默）", bool(r3["warning"]), r3["warning"])
    finally:
        ds.MENU_CFG_NAME = old_name

    print("\n%s  失败 %d / 用例见上" % ("全部通过" if not fails else "存在失败", len(fails)))
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
