# -*- coding: utf-8 -*-
"""validation/retail_crowd_recheck.py — 复核因子池"热门板块×低换手 +21.71%"（T+1）

★2026 审计修复：①市值改 PIT 逐日对齐（原用 2026-09 快照套全历史）；②行情源名动态化
（原硬编码 source='baostock'，迁移到 akshare 后只剩 18 只 → 样本静默退化）。"""
import sys, sqlite3
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
import numpy as np, pandas as pd

from data.cache import CACHE_DIR

# ★2026-10-04 D1/B1【BLOCKER】：只读连接统一走 data/ro_connect.py::connect_ro（唯一判据来源，
#   守卫 ro_connect.py:71）：`-wal`/`-journal` 非空或库文件头第 18/19 字节=2 ⇒ 拒绝 immutable、
#   回落 mode=ro。理由：`immutable=1` **完全不读 `-wal`** ⇒ bars.db 有未 checkpoint 的 WAL 时
#   **静默少读已提交行**（受控实验 1000+500 行只读到 1000 行且不报错；证据 fixes_D.md §D1）——
#   本复核要按 qfq 源覆盖挑"主导源"，少读最新行会静默改样本与结论。
from data.ro_connect import connect_ro

CACHE = str(CACHE_DIR)   # 走规范解析器（env LWQUANT_CACHE_DIR > params.yaml > <repo>/data/cache）
SINCE = "2018-06-01"

# ★源名动态化（AGENTS.md：禁止写死会变的东西）：原硬编码 source='baostock'，
#   而行情主源已完成 baostock→akshare 迁移，该过滤在本窗只剩 18 只 → 样本**静默退化**，
#   "热门×低换手 +21.71%" 的复核结论失效（实测：akshare 5561 只 / baostock 18 只）。
#   改为取 qfq 覆盖股票数最多的主导源，并显式打印所选源与覆盖。
con = connect_ro(f"{CACHE}/bars.db", timeout=5)     # ★D1/B1：见文件头（bars.db WAL 库）
_src_rows = con.execute(
    "SELECT source, COUNT(DISTINCT code) c FROM daily_bar WHERE adjust='qfq' AND date>=? "
    "GROUP BY source ORDER BY c DESC", (SINCE,)).fetchall()
if not _src_rows or not _src_rows[0][1]:
    con.close()
    raise SystemExit("!! 数据缺口：bars.db 在 qfq 口径下无可用行 → 无法复核，未产出任何结论")
SRC, SRC_N = _src_rows[0][0], _src_rows[0][1]
print(f"加载日线(qfq, 主导源={SRC} 覆盖 {SRC_N} 只；本窗共 {len(_src_rows)} 个源，"
      f"其余源行按「一票一源」剔除)…", flush=True)
df = pd.read_sql("SELECT date, code, open, close, amount FROM daily_bar "
                 "WHERE adjust='qfq' AND source=? AND date>=?", con, params=(SRC, SINCE))
con.close()
df["date"] = pd.to_datetime(df["date"])
print(f"  {len(df)} 行, {df['code'].nunique()} 只", flush=True)

# 行业（门类首字母）
con = sqlite3.connect(f"{CACHE}/stock_basic.db")
ind = pd.read_sql("SELECT code, industry FROM stock_basic", con)
con.close()
ind["code"] = ind["code"].astype(str)
ind["industry"] = ind["industry"].astype(str).str[:1]
df = df.merge(ind, on="code", how="left")
df["industry"] = df["industry"].fillna("Z")

# 行业成交额占比 → 60日滚动分位（crowd，因子池 ind_crowd_60 近似）
di = df.groupby(["date", "industry"])["amount"].sum().reset_index()
dt = df.groupby("date")["amount"].sum().reset_index().rename(columns={"amount": "tot"})
di = di.merge(dt, on="date")
di["share"] = di["amount"] / di["tot"]
di = di.sort_values(["industry", "date"])
di["crowd"] = di.groupby("industry")["share"].rolling(60, min_periods=20).rank(pct=True).reset_index(level=0, drop=True)
df = df.merge(di[["date", "industry", "crowd"]], on=["date", "industry"], how="left")

# 换手率 = amount / 流通市值（hist_mv 月度 → 日频 PIT 对齐：只允许用到该日之前已公布的月末快照）
con = connect_ro(f"{CACHE}/hist_mv.db", timeout=5)  # ★D1/B1：见文件头（hist_mv.db）
mv = pd.read_sql("SELECT month, code, circ_mv FROM hist_mv", con)
con.close()
mv["code"] = mv["code"].astype(str)
# month='YYYY-MM' 是月末快照 → 标成月末日期，backward merge 等价于"月度序列按日 ffill"：
# 月内的日只能取到上一个月末的值（当月市值要到月末才成立），不再把 2026-09 的快照套到全历史。
mv["mv_date"] = pd.to_datetime(mv["month"], format="%Y-%m") + pd.offsets.MonthEnd(0)
mv = mv[["mv_date", "code", "circ_mv"]].dropna().sort_values("mv_date")
df = pd.merge_asof(df.sort_values("date"), mv, left_on="date", right_on="mv_date",
                   by="code", direction="backward")
df["turnover"] = df["amount"] * 1000 / (df["circ_mv"] * 1e8)  # amount千元→元 / 市值元

# 截面 z（按 date 分组，列变换）
def zc(col):
    return df.groupby("date")[col].transform(lambda x: (x - x.mean()) / (x.std() + 1e-9))

df["turn_z"] = -zc("turnover")           # 低换手（换手率低）
df["crowd_z"] = zc("crowd")              # 高拥挤 = 热门
df["s_turn"] = df["turn_z"]
df["s_hot"] = 0.5 * df["crowd_z"] + 0.5 * df["turn_z"]

# 日收盘收益（持仓估值用）
close = df.pivot_table(index="date", columns="code", values="close").sort_index()
open_ = df.pivot_table(index="date", columns="code", values="open").sort_index()
ret = close.pct_change()

def bt(score_col, rebalance=10, topn=50):
    sc = df.pivot_table(index="date", columns="code", values=score_col).sort_index()
    dates = list(sc.index)
    nav = 1.0
    curve = []
    i = 0
    while i < len(dates) - rebalance:
        d = dates[i]
        d1 = dates[i + 1]           # 次日开盘买
        dend = dates[i + rebalance]  # 持有到下个调仓
        top = sc.loc[d].dropna().nlargest(topn).index
        seg = ret.loc[d1:dend, top].dropna(how="all")
        if seg.empty or d1 not in ret.index:
            i += rebalance
            continue
        r = seg.mean(axis=1).fillna(0)
        nav *= (1 + r).prod()
        curve.append((d1, nav))
        i += rebalance
    c = pd.Series(dict(curve)).sort_index()
    if len(c) < 20:
        return None
    rr = c.pct_change().dropna()
    ann = c.iloc[-1] ** (252 / (len(c) * rebalance)) - 1
    mdd = (c / c.cummax() - 1).min()
    sh = rr.mean() / rr.std() * np.sqrt(252 / rebalance) if rr.std() > 0 else 0
    return ann, mdd, sh, c.iloc[-1]

print("\n=== T+1 复算（2019-2026, 10日调仓 top50）===", flush=True)
for name, col in [("纯低换手", "s_turn"), ("热门×低换手", "s_hot")]:
    r = bt(col)
    if r:
        print(f"  {name}: 年化 {r[0]*100:+.2f}% 回撤 {r[1]*100:.1f}% 夏普 {r[2]:+.2f} 净值 {r[3]:.2f}", flush=True)
    else:
        print(f"  {name}: 样本不足", flush=True)
print("完成", flush=True)
