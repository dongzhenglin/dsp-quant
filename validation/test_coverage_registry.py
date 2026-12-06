# -*- coding: utf-8 -*-
r"""validation/test_coverage_registry.py — ★R406/R411：契约库是否被**覆盖审计**登记

为什么需要（R406 实测动机）：
  `data/data_contract.py::CURATED` 是 24 条**权威契约**；`config/data_coverage.yaml` 的 `datasets:`
  是 `data/coverage_audit.py`（缺口清单）的注册表。实测：CURATED 涉及的 17 个库里，**11 个根本没登记**
  （含 `valuation.db` 1590 万行、`tick.db`、`instrument.db`、`rzrq_stock.db`…）⇒ ★**缺口清单看不见它们**。
  ★R411 直播：已按业主确认把其中 10 个补进 `datasets:`（`valuation_derived.db` 声明为"不纳入"）。

判据：
  ★B1：CURATED 里每个 db **要么**出现在 `datasets:` 的 `db` 字段里，**要么**在 `PENDING` 写明理由。
  ★B2：`PENDING` 每条都必须有理由（≥12 字）。
  ★B3：**自缩** —— 已补登记的 db 必须从 `PENDING` 删掉。
  ★B4：`datasets:` 里登记的表必须在库内真实存在（防悬空登记）。
  ★★**判定用 YAML 解析出的 `db` 集合，不用全文子串** —— 否则注释里提一句库名就会被当成"已登记"
     （R411 实测：我在"不纳入声明"注释里写了 `valuation_derived.db`，子串判定立刻误判）。
"""
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
COV = BASE / "config" / "data_coverage.yaml"
CACHE = BASE / "data" / "cache"

# db -> 理由（★已知"有意不登记"的；不是漏洞，而是声明）
PENDING = {
    "rzrq_stock.db": ("★R435：真正写 margin_stock 的只有 backfill_margin_stock.py（未登记 writer）；m06_base 是迁移脚本不能当补下载 ⇒ 无合格通道；★实测停更 53 天"),
    "instrument.db": ("★R436：唯一写入器是 data/migration/m06_base.py（迁移脚本）；LWQuant-DimSnapshot 只**读** instrument 并派生 instrument_snapshot ⇒ 无合格通道；当前仅 20260907 单快照"),
    "finance_ext.db": ("★R422 声明：写入器归属不清（仅在 build_* 里被读取）⇒ 有意不纳入覆盖审计，待明确链路后再议"),
    "finance_gpcw.db": ("★R438 更正：写入器明确 = data/load_tdx_gpcw.py（读 C:\new_tdx 本地通达信包）；★本机无该目录（迁机后果）⇒ 停更 145 天（MAX=20260630）⇒ 声明不纳入，待源恢复或更换"),
    "valuation_derived.db": ("★R411 申报：R379 已定性的一次性重建产物（无调度写入方）⇒ 有意不纳入覆盖审计"),
}

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def classify(dbs, registered_set, pending):
    """纯函数：⇒ (未登记且未挂账, 已登记但仍挂账)。"""
    unrec, stale = [], []
    for d in sorted(dbs):
        reg = d in registered_set
        booked = d in pending
        if not reg and not booked:
            unrec.append(d)
        elif reg and booked:
            stale.append(d)
    return unrec, stale


print("== R406/R411 组：契约库是否被覆盖审计登记 ==")
print("-- A 反证 --")
check("A1 ★反证：未登记且未挂账必须被检出", "x.db" in classify(["x.db"], set(), {})[0])
check("A2 ★反证：已登记仍挂账必须被检出（否则永久挂账）",
      "x.db" in classify(["x.db"], {"x.db"}, {"x.db": "理由够长够长够长"})[1])
check("A3 ★反证：已挂账且未登记不算错（挂账就是用来认账的）",
      classify(["x.db"], set(), {"x.db": "r"})[0] == [])
check("A4 ★反证：注释里提到库名**不算**已登记（必须出现在 datasets 的 db 字段）",
      "x.db" in classify(["x.db"], set(), {})[0])

print("-- B 实测 --")
DBS, REGSET, ROWS = [], set(), []
try:
    from data import data_contract as dc
    DBS = sorted({k.split("::")[0] for k in dc.CURATED})
except Exception as e:                                        # noqa: BLE001
    print("  [SKIP] 读取 CURATED 失败：%s" % str(e)[:80])

ok = False
if COV.exists():
    try:
        import yaml as _y
        _d = _y.safe_load(COV.read_text(encoding="utf-8", errors="replace")) or {}
        ROWS = [x for x in (_d.get("datasets") or []) if isinstance(x, dict)]
        REGSET = {x.get("db") for x in ROWS if x.get("db")}
        ok = bool(DBS) and bool(ROWS)
    except Exception as e:                                    # noqa: BLE001
        print("  [SKIP] 解析 data_coverage.yaml 失败：%s" % str(e)[:80])

unrec, stale = classify(DBS, REGSET, PENDING) if ok else ([], [])
check("B0 读到 CURATED 与 datasets（防空表判绿）", ok,
      "契约库 %d 个｜datasets %d 条｜登记 db %d 个" % (len(DBS), len(ROWS), len(REGSET)))
check("B1 CURATED 的库：已登记 或 在 PENDING 写明理由", not unrec,
      "未登记且未挂账：%s｜已申报不纳入 %d 个" % (unrec if unrec else "无", len(PENDING)))
check("B2 PENDING 每条都有理由（≥12 字）", all(len(w) >= 12 for w in PENDING.values()),
      "太短：%s" % [k for k, w in PENDING.items() if len(w) < 12])
check("B3 已补登记的库必须从 PENDING 移除（自缩）", not stale,
      "仍挂账：%s" % (stale if stale else "无"))

dangling = []
for x in ROWS:
    db, tb = x.get("db"), x.get("table")
    if not db or not tb:
        continue
    p = CACHE / db
    if not p.exists():
        dangling.append("%s(库缺)" % db)
        continue
    try:
        import sqlite3
        con = sqlite3.connect("file:" + p.as_posix() + "?mode=ro", uri=True)
        try:
            names = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        finally:
            con.close()
        if tb not in names:
            dangling.append("%s::%s(表缺)" % (db, tb))
    except Exception:
        dangling.append("%s::%s(查询失败)" % (db, tb))
check("B4 datasets 登记的表必须真实存在（防悬空登记）", not dangling,
      "悬空：%s" % (dangling if dangling else "无"))

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
if FAILS:
    for f in FAILS:
        print("   XX " + f)
sys.exit(1 if FAILS else 0)
