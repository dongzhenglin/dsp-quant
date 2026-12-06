# -*- coding: utf-8 -*-
"""诊断底座池每道门槛过滤量"""
import sqlite3, csv, sys, pandas as pd
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent   # 项目根（不再依赖 CWD，BRIEF2 §4）
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from data.cache import CACHE_DIR as CACHE   # 规范解析器（env LWQUANT_CACHE_DIR > params.yaml > 仓库）

bars = sqlite3.connect(str(CACHE / "bars.db"))
bcur = bars.cursor()
last = bcur.execute("SELECT MAX(date) FROM daily_bar WHERE adjust='qfq'").fetchone()[0]
st_codes = {r[0] for r in bcur.execute("SELECT code FROM daily_bar WHERE date=? AND is_st=1", (last,)).fetchall()}
liq = dict(bcur.execute("""SELECT code, AVG(amount) FROM daily_bar WHERE adjust='qfq' AND date >= (
    SELECT DISTINCT date FROM daily_bar WHERE adjust='qfq' ORDER BY date DESC LIMIT 1 OFFSET 19) GROUP BY code""").fetchall())
bars.close()
print("bars 覆盖:", len(liq), "| ST:", len(st_codes))

delisted = set()
with open(CACHE / "delisted_list.csv", encoding="utf-8-sig") as f:
    for row in csv.DictReader(f):
        c = str(row.get("code", "")).strip().upper()
        if c:
            delisted.add(c if "." in c else c + (".SH" if c[:2] in ("60", "68") else ".SZ"))
print("退市:", len(delisted))

con = sqlite3.connect(str(CACHE / "stock_basic.db"))
ipo = {str(r[0]).upper(): r[1] for r in con.execute("SELECT code, ipo_date FROM stock_basic WHERE ipo_date IS NOT NULL").fetchall()}
con.close()
print("ipo 覆盖:", len(ipo))

# ★2026-10-06 收敛（数据边界第 38 条）：原读静态快照 circ_mv_map_full.csv（本机不存在 →
#   市值门槛恒空跑、n7 恒 0）⇒ 统一走 strategy/mv_source.py（权威源 hist_mv.db，月度/亿元/带后缀，
#   PIT：< 最新交易日所在月）。键 = 带后缀大写，与下方 `mv.get(c, 0)` 的 `c` 同格式。
from strategy import mv_source
_mv_month, mv = mv_source.load_asof(latest)
if not mv:
    print(f"!! 数据缺口：{mv_source.MV_DB.name} 无 {str(latest)[:7]} 之前的月份 → "
          f"市值门槛（<30亿）本次跳过，n7 恒为 0")
else:
    print(f"市值源 = {mv_source.MV_DB.name}::hist_mv 月 {_mv_month}（PIT < {str(latest)[:7]}），亿元")
print("市值覆盖:", len(mv))

fin = sqlite3.connect(str(CACHE / "finance.db"))
fcur = fin.cursor()
periods = fcur.execute("SELECT period, COUNT(DISTINCT code) FROM finance_report GROUP BY period ORDER BY period DESC").fetchall()
latest = periods[0][0]
for p, n in periods:
    if n >= 500:
        latest = p
        break
rows = fcur.execute("""SELECT code, period, net_profit, sq_net_profit, sq_net_yoy, roe, source
    FROM finance_report WHERE period IN (
        SELECT DISTINCT period FROM finance_report ORDER BY period DESC LIMIT 4)""").fetchall()
fin.close()
# ★K1 口径归一（唯一真源 data.finance_units，勿自创）：finance_report 是**同一行内两种口径**：
#   · `roe` = **百分数**（全表 n=293,945，p50≈2.88；tdx-gpcw 与 akshare_ths 两源一致）
#     → 必须 as_ratio()：|v|>1.5 视为百分数 ÷100，否则本脚本门控退化成"ROE<0.08%"、输出把 2.9% 打成 287.7%；
#   · `sq_net_yoy` = **比率**（★2026-09-17 裁决，**不得**用 as_ratio/÷100）——
#     依据：`stored ÷ (sq_net_profit/sq_net_profit.shift(4)−1)` 逐源复算 median(比值)=**1.000**；
#       561k 行中 r≈100（即"被误当百分数"）出现 **0 次**；tdx-gpcw 剔除「去年同期为负」子集后
#       与复算吻合 **99.98%** ⇒ tdx 的 8.3479 就是真 **+835%**，÷100 会缩成 +8.4%（原按 source 分流
#       的 tdx 分支即此误判，误缩 20,946 行）。归一动作只有一条：越界脏值（|v|>1000）→ NaN。
#   ⚠ 更正：本文件 2026-09-25（任务 K）曾把 sq_net_yoy 记为"按 source 口径不同（tdx 百分数）"，
#     该判断**是错的**（同一行里 roe 是百分数、sq_net_yoy 是比率）；根因已在
#     data/finance_units.py（2026-09-17）修正：删除 ts_mask 按源分流、绝不 ÷100。本处仅更正注释，逻辑未动。
#   门控与输出口径：本脚本的 `roe<0.08`（= ROE<8%）与输出 `×100` 本来就是按**比率**写的。
# `source` 列：`normalize_finance_frame` 自 2026-09-17 起**已不再按 source 分流**（`ts_mask` 已删除，
#   `_yoy_series` 只读 `__yoy__`），故 SELECT 里的 `source` **不再是正确性所需**，仅为溯源/诊断保留，SQL 不动。
from data.finance_units import normalize_finance_frame
fin_df = normalize_finance_frame(pd.DataFrame(
    rows, columns=["code", "period", "net_profit", "sq_net_profit", "sq_net_yoy", "roe", "source"]))
by_code = {}
for _t in fin_df.itertuples(index=False):
    by_code.setdefault(_t.code, []).append((_t.period, _t.net_profit, _t.sq_net_profit, _t.sq_net_yoy, _t.roe))
print("财报股票:", len(by_code), "| 使用 period:", latest)

n1 = n2 = n3 = n4 = n5 = n6 = n7 = n8 = 0
passed = []
for code, recs in by_code.items():
    recs.sort(reverse=True)
    p0 = recs[0]
    c = code if "." in code else code + (".SH" if code[:2] in ("60", "68") else ".SZ")
    # ★K1：归一后缺失/脏值为 NaN（不是 None）→ 判空必须用 pd.notna（`nan < 0.08` 恒 False，
    #   会让"没有 ROE 数据"的票**静默通过**质量门控）
    if not pd.notna(p0[4]) or float(p0[4]) < 0.08:      # 门控语义 = ROE < 8%（内部比率口径）
        n1 += 1; continue
    if not pd.notna(p0[3]) or float(p0[3]) <= 0:        # 单季净利同比 <= 0（符号口径与单位无关）
        n2 += 1; continue
    sq_ok = [float(r[2]) for r in recs[:4] if r[2] is not None]
    if len(sq_ok) < 3 or sum(sq_ok) <= 0:
        n3 += 1; continue
    if c in st_codes:
        n4 += 1; continue
    if c in delisted:
        n5 += 1; continue
    ipod = ipo.get(c, "")
    if ipod and ipod >= f"{int(last[:4]) - 2}-01-01":
        n6 += 1; continue
    if mv and mv.get(c, 0) < 30:
        n7 += 1; continue
    if (liq.get(c) or 0) < 0.3e8:
        n8 += 1; continue
    # ★K1：归一后 p0[4]（roe）已是**比率**，×100 才是真正的百分数（未归一前 ×100 会把 2.9% 打成 287.7%）；
    #   p0[3]（sq_net_yoy）本来就是**比率**，×100 转 % 正确（★更正：旧注释"按源差 100 倍"是误判，
    #   两源同比均为比率）。此处已被上面两道门控确保非空。
    passed.append((c, round(float(p0[4]) * 100, 1), round(float(p0[3]) * 100, 1)))

print(f"过滤: ROE<8% {n1} | yoy<=0 {n2} | 近4季 {n3} | ST {n4} | 退市 {n5} | 次新 {n6} | 市值<30亿 {n7} | 流动性 {n8}")
print(f"通过: {len(passed)}")
# ★K1 口径声明（勿把本脚本读数当成底座池漏斗）：本次已修的是**单位**口径
#   （finance_report 的 `roe` 百分数 → 经 normalize_finance_frame 归一转比率；
#    `sq_net_yoy` 本就是比率，归一动作只有"剔除越界脏值"）。
#   但本脚本与生产 `strategy/base_pool.py` 仍有 3 处**未对齐**（本任务未授权改动，待主控拍板）：
#     ① Q1 ROE：本脚本直接拿**单季** ROE 比 0.08；生产先按报告期年化（Q1×4/中报×2/Q3×4/3/年报×1，
#        base_pool.py:148）再比 MIN_ROE → 本脚本会把"单季 4% = 年化 16%"的好票判成差票；
#     ② H1 ST：生产并入 data/cache/st_current.csv 快照（bars.db 的 is_st 大面积缺失），本脚本只用 bars.db；
#     ③ H4 市值：生产用 hist_mv（PIT），本脚本用 circ_mv_map_full.csv（本机不存在 → 该关恒空跑）。
#   实测（2026-09-25）：本脚本"通过"=419，而生产 output/base_pool.json 的 stats.n=1033（2026-09-13）。
print("!! 口径声明：本脚本的「通过」数**不等于**底座池规模（与 strategy/base_pool.py 有 ROE 年化 / "
      "ST 快照 / 市值来源 3 处未对齐）→ 只可用于看「单位口径」修复后的门槛量级；"
      "要与生产一致请直接读 output/base_pool.json::stats。")
for c, roe, yoy in passed[:40]:
    print(f"  {c} ROE {roe}% yoy {yoy}%")
