# quantlab — Vibe-Trading 量化能力移植包（DSHQuant）

> 上游：[HKUDS/Vibe-Trading](https://github.com/HKUDS/Vibe-Trading)（MIT）· 快照 2026-12-06
> 移植契约：[`PORTING.md`](PORTING.md) · 落地记录：[`../docs/移植Vibe-Trading量化能力_20261206.md`](../docs/移植Vibe-Trading量化能力_20261206.md)

四层能力 + 一层适配，**不改**既有 `backtest/`、`factors/`、`risk/`、`strategy/` 与决策链。

```
quantlab/
  core/       19 个数学原语（VaR/CVaR/回撤分布/DSR/PBO/purged CV/事件研究/因子模型/
              中性化/组合 IC·ICIR/Brinson+Carino/冲击成本/ADF 协整/期权/固收/信用/HRP…）
  analysis/   回测诊断与验证（指标、回撤区间、风险透视、自助法·滚动·蒙卡、运行卡、
              regime、相关性、约束、5 个组合优化器、信号时序前视审计）
  factors/    算子层 + alpha 注册表 + 478 alpha + 严格 IC 基准（随机对照 + OOS 门）
  strategy/   策略/因子制品库（SQLite）、衰减判定、反过拟合守卫、证据库与证据门
  adapters/   bars.db 宽表 / PIT 池 / 指数基准 / 真实 A 股因子基准 / 回测深度体检
  api.py      deck HTTP 处理（11 个只读端点）
  cli.py      `python -m quantlab ...`
```

## 快速上手

```powershell
# 能力与数据状态（版本/四层 import/数据日/alpha 计数/产出）
.venv\Scripts\python.exe -m quantlab status

# 478 个 alpha 的库计数与元数据
.venv\Scripts\python.exe -m quantlab zoos
.venv\Scripts\python.exe -m quantlab alphas --zoo alpha101 --limit 20

# 真实 A 股严格 IC 基准（含随机对照与 OOS 门）
.venv\Scripts\python.exe -m quantlab bench --zoo academic --n 100 `
    --start 2023-01-01 --end 2025-06-30 --horizon 5 --top 20

# ★全库（478 个）一次跑完 → 存活表 + 归档（json/md）；再读取最近一次
.venv\Scripts\python.exe -m quantlab bench --zoo all --n 100 --start 2023-01-01 --end 2025-12-31
.venv\Scripts\python.exe -m quantlab survival
# 回测深度体检（读 output/backtest_archive/latest_<key>.json）
.venv\Scripts\python.exe -m quantlab archives
.venv\Scripts\python.exe -m quantlab deepcheck --key tech3_t5_s300_20210101_20251231 --n-trials 20 --write

# 篮子/持仓风险透视、指数 regime、策略库与衰减
.venv\Scripts\python.exe -m quantlab riskxray --weights 600519.SH:0.4,000001.SZ:0.3,601398.SH:0.3
.venv\Scripts\python.exe -m quantlab regime --names hs300,zz500 --start 2023-01-01
.venv\Scripts\python.exe -m quantlab strategies
.venv\Scripts\python.exe -m quantlab decay --id <artifact id> --horizon 5

# ★因子衰减日更（已挂进 data/daily_pipeline.py；只提示，不自动下线）
.venv\Scripts\python.exe quantlab\jobs\decay_daily.py            # 写 output/quantlab/decay_alerts_<日期>.json
.venv\Scripts\python.exe quantlab\jobs\decay_daily.py --dry-run  # 只算不写
.venv\Scripts\python.exe quantlab\jobs\decay_daily.py --strict   # 有 critical 则 rc=1（巡检用）

# 四层数值自检（75 条）
.venv\Scripts\python.exe -m quantlab selftest
```

## HTTP（deck `:8787`）

`/api/quantlab/{status,zoos,alphas,bench,archives,deepcheck,riskxray,regime,holdings_risk,survival,strategies,decay,selftest}`

`holdings_risk` 是**决策页持仓区**的后端：省略 `codes` 时读
`deck/live_api.live_holdings()`；页面把 code 列表直接传进来更省时：

```
GET /api/quantlab/holdings_risk?codes=600276.SH,002818.SZ&days=250
→ {ok, portfolio_vol_ann, contributions[{code,name,risk_contribution_ann,contribution_pct}],
   correlation{avg_abs,max,pair}, diversification, drawdown_episodes{equity_from,bars,...}}
```

## 与日链的关系

`data/daily_pipeline.py` 在「因子池报告」之后多了一步
`因子衰减体检（quantlab·只提示）`（`timeout=600, soft=True`）：
它读 `factor_pool.db` + `unified.db::factor_health_snap`，往 quantlab 策略库追加
逐日观测并给出 `critical/decayed/warning/healthy`，产物落 `output/quantlab/`。
**不改任何因子 status、不影响日链成败**。

## 财务 / 估值宽表（`fundamental` zoo 的前提）

`quantlab/adapters/fundamental.py` 把**报表行**变成 alpha 要的**列**（PIT）：

```python
from quantlab.adapters import fundamental as fund
fund.attach(panel)                      # 挂 fund:*/val:*/sector
# 或单独取
p = fund.load_fundamental_panel(codes, "2024-01-01", "2024-12-31")   # 17 个 fund:*
v = fund.load_valuation_panel(codes, "2024-01-01", "2024-12-31")     # val:pb/ps_ttm/dv_ttm
```

* **累计/单季自动判定**（`is_cumulative` / `_dequarter`）：`financials_ts`/`cashflow` 是 YTD，
  `income` 是单季；判错会让 TTM 翻倍。
* **PIT**：TTM 的可用日 = 最近 4 个单季里**最晚的公告日**（实测 600519 2024 年报 174.14B
  只在 2025-04-03 当天可见，前一日仍是 168.37B 的三季报 TTM）。
* 已知代理：`gross_profitability` 用毛利率(%)×营收TTM/总资产（成本列缺失）；
  `dv_ttm` 用**除权日**（分红表无公告日）。
* `bench --zoo all` 因此覆盖 **5/5 库 = 474/478** 个 alpha。

## 在 Python 里用

```python
from quantlab.adapters import data, backtest, factor_bench

# 1) 真实面板（qfq，收益由同一复权口径 close 派生）
panel = data.load_panel(n=300, start="2021-01-01", end="2026-11-27")

# 2) 严格 IC 基准（alpha101 全库）
res = factor_bench.run_zoo_bench("alpha101", n=100, start="2023-01-01", end="2025-06-30", horizon=5)
summary = factor_bench.bench_summary(res)          # counts / top / by_theme

# 3) 回测深度体检（主引擎归档 → 指标/回撤区间/VaR/自助法/滚动/DSR）
report = backtest.deep_check_archive("tech3_t5_s300_20210101_20251231", n_trials=20)

# 4) 篮子风险透视（逐标的波动贡献可加）
xr = backtest.risk_xray_basket({"600519.SH": 0.5, "000001.SZ": 0.5})
```

## 口径（不可违反）

- 收益链：`close(qfq).pct_change(fill_method=None)`；**不用**面板里现成的 `ret`
  （它是 `close/preclose-1`，`preclose` 未复权，会产生假跳空）。
- 指数：`adjust='none'`（bars.db 里指数 qfq/hfq 只有 4 行占位）。
- 前瞻收益：`close.shift(-h)/close-1`，末 h 行 NaN；h>1 按非重叠采样。
- 股票池：PIT（只用 `date<=asof`），剔除指数前缀代码。
- 只读：不写生产库；重活只在 `--write` 时落 `output/quantlab/*.json`。
- **不产生买入指令**；alpha 基准只是候选证据，入池仍须九步验收。
