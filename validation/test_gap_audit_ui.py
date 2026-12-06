# -*- coding: utf-8 -*-
"""validation/test_gap_audit_ui.py — ★R707「缺口清单 + 一键刷新 + 补下载」守卫

为什么有这一组
--------------
2026-11-28 业主需求：把「缺哪些数据」放进 **数据 → 数据湖概览**，并支持「一键更新缺口状态」与
「按表补下载」。这条链有四段（体检器产物 → 配置通道 → 接口 → 页面），任何一段断了的表现都是
**用户点按钮没反应 / 补错表 / 跑到仓外脚本** —— 都是"看得见却最难自诊断"的缺陷，所以逐段做静态门禁：

A 组（配置 ↔ 接口 ↔ 页面 一一对应）
  A1 `config/gap_audit.yaml` 可解析，refill 的 key 都是 `<db>.db::<table>` 形态
  A2 每条 cmd 的**第一项必须是仓内 data/ tools/ scripts/ 下的相对路径，且文件存在**
  A3 cmd 里不允许绝对路径 / `..` / shell 元字符（`;&|$` 反引号）—— 后端不经过 shell，但别给机会
  A4 `deck/live_api.py` 有 live_gap_audit / gap_audit_refresh / gap_refill 三个函数
  A5 `deck/deck_server.py` 有 3 条路由（GET gap_audit / POST gap_audit_refresh / POST gap_refill）
  A6 `ui_v2/pages/data.html` 有缺口清单区块（#lk-gap / data-gaprefill / gap_audit_refresh / gap_refill）
  A7 `.example` 与真实 yaml **逐字节一致**（AGENTS.md 铁律第 3 条）
B 组（反证 + 数据面）
  B1 ★反证：把 cmd 换成绝对路径/仓外脚本/带 `;` 的串 ⇒ A2/A3 的判据必须判红
  B2 最新缺口清单里的每张表都要在配置里有**明确决定**（cmd 或 note 写清不可补）—— 不许"没登记"
  B3 缺口清单产物若不存在 ⇒ 只提示不判红（首次部署尚未跑过体检器属正常）
"""
import json
import re
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
CFG = BASE / "config" / "gap_audit.yaml"
EX = BASE / "config" / "gap_audit.example.yaml"
PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def _load(p=CFG):
    try:
        import yaml
        return yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except Exception as e:                                   # noqa: BLE001
        print("[warn] 读取失败 %s: %s" % (p, e))
        return None


def _cmd_problem(cmd, base=BASE):
    """返回问题字符串；None = 合规（这是 A2/A3 的唯一判据，B1 反证也用它）"""
    if not isinstance(cmd, list) or not cmd:
        return "cmd 为空或不是数组"
    head = str(cmd[0])
    if Path(head).is_absolute() or re.match(r"^[A-Za-z]:", head):
        return "cmd[0] 是绝对路径：%s" % head
    if ".." in Path(head).parts:
        return "cmd[0] 含 ..：%s" % head
    if not head.startswith(("data/", "tools/", "scripts/")):
        return "cmd[0] 不在 data/ tools/ scripts/ 下：%s" % head
    if not (base / head).exists():
        return "脚本不存在：%s" % head
    for a in cmd:
        s = str(a)
        if any(ch in s for ch in (";", "&", "|", "$", "`", "\n")):
            return "参数含 shell 元字符：%r" % s
    return None


def main():
    cfg = _load()
    check("A1 config/gap_audit.yaml 可解析", cfg is not None)
    if not cfg:
        print("\nPASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
        return 1
    refill = cfg.get("refill") or {}
    bad_keys = [k for k in refill if "::" not in k or not k.split("::")[0].endswith(".db")]
    check("A1b refill 的 key 都是 <db>.db::<table>", not bad_keys, bad_keys[:3])

    problems = []
    for k, v in refill.items():
        cmd = v.get("cmd") or []
        if not cmd:
            continue                                     # 显式不可补：允许空，但必须写 note
        p = _cmd_problem(cmd)
        if p:
            problems.append("%s: %s" % (k, p))
    check("A2/A3 每条 cmd 都是仓内脚本且无 shell 元字符", not problems, problems[:3])

    no_note = [k for k, v in refill.items() if not (v.get("cmd") or []) and not (v.get("note") or "").strip()]
    check("A2b 不可补的表必须写明 note（原因）", not no_note, no_note[:3])

    la = (BASE / "deck" / "live_api.py").read_text(encoding="utf-8", errors="ignore")
    check("A4 接口三函数存在",
          all(("def %s(" % f) in la for f in ("live_gap_audit", "gap_audit_refresh", "gap_refill")))

    ds = (BASE / "deck" / "deck_server.py").read_text(encoding="utf-8", errors="ignore")
    check("A5 路由三条存在",
          all(s in ds for s in ('"/api/live/gap_audit"', '"/api/live/gap_audit_refresh"',
                                '"/api/live/gap_refill"')))

    html = (BASE / "ui_v2" / "pages" / "data.html").read_text(encoding="utf-8", errors="ignore")
    check("A6 页面区块存在",
          all(s in html for s in ("lk-gap", "data-gaprefill", "gap_audit_refresh", "gap_refill")))

    check("A7 .example 与真实 yaml 一致",
          EX.exists() and EX.read_bytes() == CFG.read_bytes(),
          "size %d vs %d" % (EX.stat().st_size if EX.exists() else -1, CFG.stat().st_size))

    # B1 反证
    bad = [["C:/Windows/system32/calc.exe"], ["../../evil.py"], ["data/x.py; rm -rf /"]]
    check("B1 ★反证：绝对路径/仓外/shell 元字符都被判红",
          all(_cmd_problem(c) for c in bad), [_cmd_problem(c) for c in bad])

    # B2 清单里的每张表都要有决定
    js = sorted((BASE / "output" / "report").glob("gap_audit_*.json"),
                key=lambda q: q.stat().st_mtime)
    if not js:
        print("  ~~  B3 跳过：还没有缺口清单产物（先跑 tools/audit_gaps.py）")
    else:
        d = json.loads(js[-1].read_text(encoding="utf-8"))
        keys = ["%s::%s" % (it.get("db"), it.get("table"))
                for it in (d.get("items") or []) if (it.get("missing_days") or 0) > 0]
        missing = [k for k in keys if k not in refill]
        check("B2 清单里每张缺口表都在配置里有决定", not missing, missing[:3])

    print("\n================================================================\n"
          "PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
    return 0 if not FAILS else 1


if __name__ == "__main__":
    sys.exit(main())
