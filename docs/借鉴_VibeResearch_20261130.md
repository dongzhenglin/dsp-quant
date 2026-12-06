# 借鉴 Vibe-Research 对照评审（2026-11-30）

> 对象：[`simonlin1212/Vibe-Research`](https://github.com/simonlin1212/Vibe-Research) ——
> A 股/美股/港股投研工作台（MIT；**3,985 star / 747 fork**；TypeScript；168 个数据端点；
> 支持 Claude Code / Codex / WorkBuddy / 任意模型 API；最后推送 2026-11-28）。
> 目的：找能补 DSHQuant 真实缺口的点，并**按顺序直接落地**（本轮已实现 P0 三件）。
> 方法：拉 README（72 KB）核对功能/口径/边界，再对 DSH 全仓核对。

---

## 0. 结论（5 行）

1. Vibe 的差异化不在数据量，而在**证据纪律**：报告里每个数字必须能回查到 `[E#]` 出处或 `[C#]` 计算，
   否则标 `〔未核实〕` 且报告记「不完整」；它的美股硬测试是「报告数字 **142/142** 对上出处」。
2. 它的「个股深挖」固定**六阶段**（公司画像→财务→盈利预期→估值→风险→报告），
   每阶段保留资料/计算依据/来源冲突/数据缺口；**缺数据记缺口、不写 0**。
3. 它的「多空辩论」要求不同视角围绕同一份资料给支持/风险/反驳，并**保留未解决分歧**。
4. DSH 有验证链/因子报告/Deck，但**没有证据台账、没有六阶段深挖、没有多空辩论** —— 这三件是真缺口。
5. 因此本轮抄「纪律与结构」，不抄它的 TypeScript/桌面壳/168 端点实现；三件全部带反证守卫。

---

## 1. Vibe 的关键事实（README 实测）

| 维度 | 事实 |
|---|---|
| 定位 | 投研工作台：自选/持仓、每日复盘、产业资讯、产业研究、个股深挖、回测、研报库；168 个数据端点 |
| **个股深挖** | 六阶段：公司画像 → 财务 → 盈利预期 → 估值 → 风险 → 报告；保留每阶段资料/计算依据/来源冲突/数据缺口；港股美股按公告日筛财务、币种先换算 |
| **证据纪律** | 报告「推断」每条标可信度（已披露证实/有依据推断/未核实线索/被反证）；除未核实外必须写证据或计算编号；没编号且找不到出处的数字交付前换 `〔未核实〕`，报告标不完整 |
| **我的研报** | 导入 PDF/DOCX/TXT/MD/CSV，检索、围绕资料提问；引用可回查原文（PDF 带页码；扫描件先 OCR） |
| **多空辩论** | 不同视角围绕同一份资料给支持理由/风险/反驳，找尚未解决的分歧；报告存「研究记录」 |
| **回测** | 自然语言描述规则→追问缺条件→历史回测；43 项指标、月度/年度表、最深 5 段回撤、扣费前后对照、4 张图 |
| 边界（自述） | 港股/美股研究仅在 Claude Code 订阅下真跑过；ADR 换股比未处理；Windows 未实机验收；研报引用不代表推论正确 |

---

## 2. DSHQuant 现状（对照）

| Vibe 能力 | DSH 现状 | 结论 |
|---|---|---|
| 研报库/证据台账（E#/C#/未核实） | **缺**：有报告/文档，无「数字↔出处」台账 | **P0 补** |
| 个股深挖六阶段 | **缺**：有 Pitch/因子卡，无固定六阶段 + 缺口清单 | **P0 补** |
| 多空辩论与未解决分歧 | **缺**：有验证链/风控红旗，无结构化多空裁决 | **P0 补** |
| 每日复盘 | **部分**：`daily_signal`/`brief` 有数据，无「市场状态/情绪/资金」结构化复盘 | P1 |
| 产业研究/候选池 | **有**（三层池、行业因子） | 不抄 |
| 回测指标/图表 | **有**（tearsheet/43 项量级） | 不抄 |
| 研报 PDF 解析/OCR | 无 | P2（依赖重） |
| 多模型 API 模板 | 有 Agent 网关/DeepSeek | 不抄（DSH 单模型） |

---

## 3. 本轮已落地（按建议顺序）

### P0-1 研报库/证据台账（`research/notes.py`）

- SQLite 三表 `notes/evidence/calcs`；E#/C# 按 note 递增；
- `verify_report(note_id, text)`：数字 ±40 字符内无 `[E#]/[C#]` 且未标 `〔未核实〕`、非日期 ⇒ 列为 `uncited`；
- `export_markdown`（正文+证据表+计算表+缺口）、`search`、状态 `draft/complete/incomplete/archived`；
- 守卫 `test_research_notes` **5/0**（编号/导出/裸数字检出/未核实豁免/日期不误报/检索）。

### P0-2 个股深挖六阶段（`research/deep_dive.py`）

- provider 注入；六阶段逐段 `ok|gap`，缺数据记缺口**不补零**；
- 派生指标写 `calcs`（净利率、PE 校验），原始数写 `evidence`；有 store 时自动建 note；
- PE 口径冲突（市值/净利润 vs pe_ttm 偏差 >20%）写进该阶段 gaps；
- 守卫 `test_deep_dive` **6/0**（全量 ok/缺数据 gap/PE 冲突/正文可回查）。

### P0-3 多空辩论（`research/debate.py`）

- 证据分级权重 `disclosed=3 / inference=2 / unverified=1 / refuted=0`；
- `bear ≥ 1.5×bull ⇒ bear`、反之 `bull`、接近 ⇒ `contested`、只有未核实 ⇒ `insufficient`；
- `unresolved` 保留未核实/被反证条目；落 note 时正文带 `[C1]`；
- 守卫 `test_debate` **8/0**（bull/bear/contested/insufficient/未解决/落库）。

---

## 4. 建议的后续顺序（P1/P2）

| # | 借鉴点 | DSH 缺口 | 建议 |
|---|---|---|---|
| P1-1 | **每日复盘（结构化）** | 有数据无四块复盘 | ✅ R724 已落地 `research/daily_review.py`（四块/gap 不补零/标签规则） |
| P1-2 | **事件回看（event study）** | 无多窗口超额 | ✅ R724 已落地 `research/event_study.py`（前5/0-1/0-5/0-20） |
| P1-3 | **来源冲突登记** | 无通用多源冲突表 | ✅ R724 已落地 `notes.conflicts`（X#/delta/导出表） |
| P2-1 | 研报 PDF/DOCX 解析 | 无 | 用现有 `python-docx`/pypdf 做本地导入；扫描件 OCR 不做 |
| P2-2 | 自然语言→回测规则 | 规则需手写 | ✅ R726 已落地 `research/nl_rules.py`（解析/追问/不支持清单；不执行） |

---

## 5. 明确不抄

| 不抄 | 理由 |
|---|---|
| TypeScript 桌面壳/168 端点复刻 | DSH Deck + Python 已覆盖 |
| 多模型 API 模板（Claude/Codex/WorkBuddy） | DSH 单模型 + Agent 网关；接多模型是运维负担 |
| PDF OCR/扫描件 | 依赖重、本地无 OCR 链 |
| 43 项指标全量复刻 | DSH 已有 tearsheet/逐笔统计，按需补 |

---

## 6. 本轮实测数据

```
Vibe: 3,985 star / 747 fork / MIT / TypeScript / 168 端点 / README 72,072 B
关键口径: 六阶段深挖、E#/C# 证据、142/142 硬测试、可信度四档、缺口不写 0
DSH: 新增 research/{notes,deep_dive,debate}.py + 3 守卫
     套件 139 → 148（含并发会话新增；本轮 +3）
```

---

## 7. R724 追加（2026-11-30 13:4x）—— P1 三件收口

- **P1-1 每日复盘**：`research/daily_review.py` 四块（市场状态/短线情绪/中长线/资金去向）；
  缺键 ⇒ `gap` + `missing`，不写 0；标签写死规则；守卫 4/0。
- **P1-2 事件回看**：`research/event_study.py` 四窗口（-5~-1 / 0~1 / 0~5 / 0~20）相对指数超额，
  缺事件日/窗口不足 ⇒ `skipped`；空事件 n=0/mean=None；守卫 4/0。
- **P1-3 来源冲突**：`research/notes.py` 新增 `conflicts` 表（X#/delta/asof/导出表）；守卫 6/0。
- P2（PDF/DOCX 导入、自然语言→回测）仍保留。

---

## 8. R726 追加（2026-11-30 17:2x）—— 生产 adapter + P2

- **生产 adapter**：`research/providers.py` —— `daily_provider(date)` 读 breadth/sentiment 缓存 + bars.db
  （涨跌家数/成交额/跌停/沪深300 5/20 日收益）+ moneyflow_board（行业流入 Top）；`make_daily_review`；
  `event_study_db(code, events)` 用 bars.db + `SH.000300` 算多窗口超额。守卫 5/0（11-27 复盘 complete）。
- **P2-1 研报导入**：`research/import_docs.py`（md/txt/csv/docx/pdf → note + 每条 evidence；无 OCR）。
  守卫 4/0。**边界**：本机未装 `python-docx`（导入 docx 会明确报错）；PDF 用 pypdf 6.19。
- **P2-2 自然语言→回测规则**：`research/nl_rules.py`（均线交叉/突破/RSI/止损/持有/买入持有；
  缺阈值进 questions；MACD/KDJ/BOLL 进 unsupported；只出 spec 不执行）。守卫 6/0。
