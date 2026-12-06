# quantlab 移植契约（Porting Contract）

本包把 **HKUDS/Vibe-Trading**（https://github.com/HKUDS/Vibe-Trading ，MIT）中
量化数学 / 回测诊断 / 因子库 / 策略跟踪 四块能力移植进 DSHQuant。

上游快照：`main` 分支，抓取日 **2026-12-06**（逐文件从 jsDelivr 镜像取，见
`_vibe_src/repo`，本地工作副本）。上游路径在每份移植文件头部注明。

## 目录

| 本包 | 上游来源 | 说明 |
|---|---|---|
| `quantlab/core/` | `agent/src/quantlib/` | 纯数学原语（无 IO、无 DSHQuant 依赖） |
| `quantlab/analysis/` | `agent/backtest/`（诊断/验证层） | 回测指标、回撤区间、风险透视、自助法/滚动/MC 验证、运行卡、regime、相关性、约束、优化器 |
| `quantlab/factors/` | `agent/src/factors/` | 算子库、alpha 注册表、478 个 alpha zoo、严格 IC 基准（含随机对照） |
| `quantlab/strategy/` | `agent/src/strategy_store/`、`agent/src/strategy_discovery/` | 策略库、衰减监控、反过拟合守卫 |
| `quantlab/adapters/` | 新写 | DSHQuant 数据桥（bars.db / panel / 回测产出） |

## 硬规则

1. **只新增，不改既有模块**。不得修改 `backtest/`、`factors/`、`risk/`、`strategy/`、
   `deck/` 下任何既有文件（`deck/deck_server.py` 的路由与 `validation/test_stress_suites.py`
   的挂载由集成阶段统一做，移植阶段不动）。
2. **导入路径改写**（只这三类）：
   - `from src.quantlib.X` → `from quantlab.core.X`
   - `from backtest.X` → `from quantlab.analysis.X`
   - `from src.factors.X` → `from quantlab.factors.X`
3. **不引入新第三方依赖**。venv 实况：Python 3.13.17 / numpy 2.5.3 / pandas 3.0.5 /
   scipy 1.18.1 / sklearn 1.9.1 / pydantic 2.13.5 / numba 0.67.0 / matplotlib / plotly。
   **没有** statsmodels、arch、cvxpy、bottleneck。上游用到它们的函数必须：
   - 优先改用已有依赖（scipy/sklearn/自写 OLS）；
   - 无法替代时保留函数签名，运行到该分支时抛 `RuntimeError("需要 <包名>：<安装命令>")`，
     **不得**在 import 期失败。
4. **pandas 3.0 兼容**：禁止 `Series.append`、`df.iteritems`、`inplace=True` 依赖、
   `fill_method` 缺省变化的隐式行为；`pct_change()` 一律显式 `fill_method=None`。
5. **纯函数优先**：`core/` 与 `factors/` 不做网络/数据库 IO。`analysis/` 只接受内存
   DataFrame/dict，不自己取数（取数在 `adapters/`）。
6. **每个移植模块必须能 `import quantlab.<层>.<模块>` 成功**，并至少跑一次合成数据
   冒烟（见各 agent 的自检要求）。
7. **文件头标记**（放在模块 docstring 之后的第一行注释）：
   `# 移植自 HKUDS/Vibe-Trading (MIT) — agent/src/quantlib/risk.py @ 2026-12-06`
8. **每层提供 `selftest.py`**：模块级 `def run() -> dict`，对合成数据跑一组断言，
   返回 `{"ok": int, "fail": int, "cases": [{"name","ok","detail"}...]}`；失败不抛异常。
   集成阶段的 `validation/test_quantlab_*.py` 直接调用它。
9. **不得 `pip install`**，不得改 `requirements.txt`；缺依赖按第 3 条降级。

## 与 DSHQuant 既有能力的边界（不可越过）

- 决策链（L0 择时 / L2 Pitch / 执行）**不因本包改变**；quantlab 只提供研究、诊断、
  因子候选与验证工具，**不产生买入指令**。
- 回测主引擎仍是 `backtest/bt_runner.run_backtest`（T+1 开盘成交、一字板过滤、
  `data/fee_schedule` 按日成本）。quantlab 不复制它的撮合逻辑，只做**指标/诊断/验证**。
- 已证伪结论（GTJA191 全量、Qlib alpha158 直接入池等）不因引入 alpha zoo 而失效：
  zoo 是**候选生成与基准工具**，入池仍需五步验收。
