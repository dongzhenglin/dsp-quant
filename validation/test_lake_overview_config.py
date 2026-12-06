# -*- coding: utf-8 -*-
r"""validation/test_lake_overview_config.py — ★R163：「数据湖概览」展示元数据必须与配置键**一一对应**

为什么有这一组（R163 实测）
---------------------------
`config/data_coverage.yaml` 在 2026-10-08 新增了「数据湖概览」展示元数据
（`semantics_vocab` / `heat_modes` / `layers` / `lake_overview` / `display`），
且该文件自己的注释里就点名了本守卫：

    # ★与 datasets[]（含下面的 event_series）的 key 必须**一一对应**：
    #   守卫 validation/test_lake_overview_config.py 逐键核对（缺一条 / 多一条 / 拼错都红）

本组把这个承诺兑现成可复跑的门禁。要防住的错法（都真实存在过或极易发生）：
  · 新登记了一个数据集，忘了在 `display` 里加展示元数据 ⇒ 页面上那一行凭空消失；
  · `display` 里加了一条，但 `datasets[]`/`event_series`/`live_api` 里没有 ⇒ 页面多出一行假数据；
  · 语义 / 热力模式 / 层 / row_count 写错字（`by_Date`、`layer: markets`）⇒
    builder 会把它当"没有元数据"处理或画错颜色，而**不会报错**（静默降级最危险）；
  · `.example` 模板忘了同步（AGENTS.md 架构铁律第 3 条：「新增配置同时给 `.example` 模板」）；
  · `legend` 的码值改了，而 `data/build_lake_matrix.py` 的 `C_*` 常量没改（或反之）⇒
    页面配色与图例文案对不上。

★R347 增补（数据层每一行的「补下载」按钮）
------------------------------------------
`config/data_coverage.yaml` 新增 `refill:` 段（每数据集一条补下载通道）。本组把
「配置有通道 ≠ 页面有按钮 ≠ 路由存在」这三者的**任何一处缺失**都变成红，因为它们的
共同表现是**用户点了没反应 / 按钮不见了** —— 用户看得见、却最难自己诊断的一类缺陷：
  · 新登记一个数据集，忘了给 `refill` 条目 ⇒ 页面那一行没有补下载按钮（静默缺失）；
  · 一条里同时写了 `task` 和 `cmd` ⇒ 接口只按 task 优先，cmd 被静默丢掉；
  · `task` 名拼错或指向一个没有计划任务的脚本 ⇒ 按钮可点、后端起不来；
  · `cmd[0]` 写成绝对路径 / 仓外路径 / 手滑路径 ⇒ 接口拒绝执行或起错文件；
  · `.example` 模板忘了同步 `refill` 段（AGENTS.md 铁律第 3 条）。

★R348 增补（数据层**不折叠** + 滞后项**一键补下载**）
----------------------------------------------------
用户需求原文：「所有数据层不折叠，完全展示每个数据集；如数据滞后，在滞后项增加"补下载"
功能，支持一键补下载数据」。两件事都落在 `ui_v2/pages/data.html` + `deck/live_api.py`：
  · 数据层由 `<details class="lk-layer">` 下拉改为常显 `.lk-layer-hd`（点标题不再收起）；
  · 「滞后」指标旁加「一键补下载（N）」按钮 ⇒ `POST /api/live/lake_refill_batch {scope:lag}`
    ⇒ 后端把 status ∈ **lag/stale** 的数据集排进**顺序队列**（一个跑完再起下一个）。
要防住的错法（每一种都表现为「按钮点了没反应 / 进度看不见 / NAS 被并发拖死」）：
  · 只有逐行 `lake_refill`，批次端点 / 路由缺失 ⇒ 按钮 404（死配置）；
  · 页面又折起来（`<details>`）⇒ 违背「不折叠、完全展示」；
  · 批次改成**并发**拉起 N 个下载进程 ⇒ 人为制造 R347 现场那种盘面争用
    （断言 `_th.Thread(` 恰 1 处，且必须有「等上一项跑完」的等待循环）；
  · **不同尺**：后端候选集不是 lag+stale，或页面「滞后」指标不从 lag+stale 算
    ⇒ 按钮上写的数字与它真去补的那批数据集不是同一批；
  · 进度回传断链（接口不下发 `refill_batch` / 页面不渲染）⇒ 一键点完是黑盒。

★R351 增补（一键补下载的**终止状态分档**）：
  现场 m01648：业主 2026-10-16 21:01 真点了一次「一键补下载（10 项）」，
  `finance_report`（`data/fetcher_finance.py`，重 CPU）在 1801.9s 被队列记成 **failed**，
  而它的后台进程仍在跑；同一队列里 `quality` 的 rc=1 是**真失败**（缺 Tushare token）。
  ⇒ 「等待窗口内没跑完」与「真失败」被混为一桶，用户会去查一个其实还在正常工作的任务。
  修法：四档 —— 跑了（rc=0）/ 部分完成（rc=6，脚本自报到单轮预算，下轮续传）/
  仍在跑（等待窗口内没结束、或锁已释放但台账无结束记录）/ 真失败（rc≠0 且 ≠6）。
  要防住的错法（每一种都表现为「页面把还在跑的任务报成失败」）：
  · `timed_out` 分支又塞回 `failed`；       · rc=6 没有单列（与真失败混桶）；
  · 状态快照缺 `n_partial` / `n_still_running`（后端分档、页面看不见）；
  · 页面 `lkBatchLine` 不渲染这两档（用户仍读成"失败 n 项"）。

断言：
  A 反证：合成坏配置，必须被检出（A1 缺一条 / A2 多一条 / A3 拼错语义 /
     A4-A7 补下载：好 refill 判干净 / 少一条 / task 名不在清单 / 同时给 cmd 和 task /
     A8-A12 一键补下载：真实源码判干净 / 抽掉批次端点 / 抽掉等待循环 / 把数据层折回去 /
     批次状态锁写成普通 Lock（自死锁）/
     A13-A15 每日更新数据：真实源码判干净 / 不把 daily_update 挂进任务接口 / 把分类硬编码 /
     A16-A19 终止状态分档：真实源码判干净 / 超时分支又塞回 failed / rc=6 不走 partial 分支 /
      页面不渲染「仍在跑」档）
  B1 两个 yaml 都能解析成映射，且五个段全在
  B2 `display` 的 key 与 `datasets[] + event_series + live_api` 的 key **双向差集都空**（各 25 个）
  B3 `display` 每条取值命中词表（semantics / heat_mode / layer / row_count / cadence_days / granularity）
  B4 `legend` 码值恰为 {0,1,2,3,4} 且无重复
  B5 `lake_overview` 必备键齐全，且 `max_days` / `budget_s` 与 builder 的常量一致，
     且 `C_OUTSIDE…C_NONE = 0,1,2,3,4` 仍在 builder 源文件里（跨文件口径对拍）
  B6 `.example` 与真实 yaml 逐键同构（key 集 / display 取值 / legend / lake_overview 全等）
  B7 生产者任务已登记（`config/tasks.yaml` 里有脚本 = `data/build_lake_matrix.py` 的任务）
  B8 多载体 `carriers` 形状合法（kind ∈ {sqlite, parquet_dir, zip_dir}；必填字段齐全；
     count_rows/dates 是 bool）＋ builder 的 `CARRIER_KINDS` 与本守卫同集
     ＋ minute_1m/minute_5m/fund_flow/lhb_gdhs_margin_dividend 四条**必须**已声明载体
  B9 `carriers` 里声明的 parquet_dir / zip_dir 在本机**真实存在**（防手滑路径；
     ★这是本轮「分钟假缺口」的根因防线 —— 路径写错就会退回只认 minute.db）
  B10 `refill` 与 20 个数据集 key 一一对应，且每条通道**恰好一种**
     （task | cmd | unavailable），task 名都在 `config/tasks.yaml` 的清单里
     （★「不在清单」= 按钮可点但后端起不来，是本组最要紧的一条）
  B11 `refill.cmd` 声明的脚本在本机真实存在（防手滑路径）
  B12 `.example` 的 `refill` 段与真实 yaml 全等（AGENTS.md 铁律第 3 条）
  B13 **三方对拍**：`deck/deck_server.py` 有 `POST /api/live/lake_refill` 路由
     ＋ `deck/live_api.py` 有 `lake_refill()` / `refill_info()`
     ＋ `ui_v2/pages/data.html` 有 `data-lkrefill` 按钮且 POST 同一路径
     （任一处缺 = 「死配置」：配置写了页面没按钮，或按钮可点后端 404）
  B14 一键补下载：三处接线齐（批次端点 / 路由 / 页面按钮）＋ 数据层**不折叠**（无 `<details>`）
     ＋ 顺序队列（补下载 worker 恰 1 个线程、有等待上一项跑完的循环）
  B15 「滞后」同一把尺：后端候选集 = status ∈ lag/stale ⇄ 页面「滞后」指标 = lag+stale
  B16 一键补下载的进度回传（`out["refill_batch"]`）与页面渲染（`lkBatchLine(`）都在
  B17 「任务」页「每日更新数据」：分类从矩阵 `layers` 读（不硬编码）＋ 逐项「手动触发」
     （`data-lkrefill` → `POST /api/live/lake_refill`）＋ 分类级「更新本类」
     （`data-lkupdall` → `POST /api/live/lake_refill_batch`）＋ 新鲜度用 `lkSt(r.status)`
  B18 该段的标题 / 分类标题都由接口下发（`esc(s(du.title))` / `esc(s(g.label))`），
     且 `daily_update` 的两份真源自述都指回 `config/data_coverage.yaml`（`::layers` / `::refill`）
     —— 与「数据湖概览」同一套分层、同一套触发通道，零新增配置
  B19 一键补下载**终止状态四档**（★R351）：`_REFILL_PARTIAL_RC` 存在、`_REFILL_BATCH` 有
     `partial` / `still_running` 桶、`timed_out` 与「锁释放但无结束记录」都归 `still_running`
     （**不再计入失败**）、rc=6 走 `partial` 分支、快照回传 `n_partial` / `n_still_running`
  B20 页面 `lkBatchLine` 渲染这两档（含「仍在后台跑」文案）—— 后端分档但页面不显示 = 白分

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_lake_overview_config.py
"""
import io
import re
import sys
from pathlib import Path

import yaml  # noqa: E402

BASE = Path(__file__).resolve().parent.parent
REAL = BASE / "config" / "data_coverage.yaml"
EXAMPLE = BASE / "config" / "data_coverage.yaml.example"
BUILDER = BASE / "data" / "build_lake_matrix.py"
TASKS = BASE / "config" / "tasks.yaml"
SECTIONS = ("semantics_vocab", "heat_modes", "layers", "lake_overview", "display")
PASSES, FAILS = [], []


def matrix_rebuild_problems(api: str, ui: str, builder: str) -> list[str]:
    """★R355：补下载收尾必须自动重建 `data/cache/lake_matrix.json`，且页面要显示重建进度。

    为什么必须门禁（现场）：2026-10-17 业主报「经过多轮一键补下载但状态没有任何变化」。
    根因不是数据没补上，而是**矩阵不重建** —— 页面读的 `lake_matrix.json` 只有计划任务
    `LWQuant-LakeMatrix`（每天 20:10）会写；`lake_refill` / `lake_refill_batch` 跑完 rc=0、
    数据确实落库，页面却还在显示 21.9 小时前的快照（实测 quality 补完后水位早就 2026-09-30，
    页面仍写 2026-06-30）。这条链断在哪一环，表现都只是"点了没反应"，用户自己无法诊断：
      · 收了尾但不重建 ⇒ 状态永远停在旧快照（本次缺陷）；
      · 重建是同步跑的（47s）⇒ 页面/接口超时；
      · 重建了但快照里没下发状态 ⇒ 用户不知道要等；
      · 页面不轮询重建中的状态 ⇒ 必须手动刷新才看到变化。
    """
    p: list[str] = []
    # ① 后端：构建器入口 + 异步分离（绝不能在 HTTP 线程里同步算矩阵）
    if "def _matrix_rebuild_async(" not in api:
        p.append("live_api.py 没有 _matrix_rebuild_async()（收尾后无重建入口）")
    if '_MATRIX_BUILDER = "data/build_lake_matrix.py"' not in api:
        p.append("live_api.py 没有把构建器路径写成 data/build_lake_matrix.py")
    if "creationflags" not in api or "DETACHED" not in api:
        p.append("重建进程不是 detached（会随 Deck 退出 / 或阻塞请求线程）")
    # ② 后端：三个触发点（批次收尾 + 单项 task 通道 + 单项 cmd 通道）
    if "refill_batch:%d 项" not in api:
        p.append("批次收尾没有触发矩阵重建 ⇒ 一键补下载后页面仍是旧快照（本次缺陷）")
    _single = api.count('_matrix_rebuild_async("refill:%s" % out["key"])')
    if _single < 2:
        p.append("单项补下载的触发点只有 %d 处（task 通道 / cmd 通道都要有）" % _single)
    # ③ 后端：快照里下发重建状态（页面据此显示"正在重建"）
    if 'snap["matrix"] = _matrix_build_state()' not in api:
        p.append("refill_batch 快照里没有 matrix 字段（页面拿不到重建进度）")
    if "def _matrix_build_state(" not in api or "age_s" not in api:
        p.append("_matrix_build_state() 缺失或没算产物 age_s")
    # ④ 前端：三档文案（重建中 / 已重建 / 失败）
    for need, why in (("正在重建数据湖矩阵", "重建中"), ("矩阵已重建", "已重建"), ("矩阵重建失败", "失败")):
        if need not in ui:
            p.append("data.html 没有「%s」档文案（用户看不到%s）" % (need, why))
    # ⑤ 前端：重建中必须继续轮询（否则必须手动刷新）
    if "_mxRunning" not in ui or "_rb.running || _mxRunning" not in ui:
        p.append("data.html 在矩阵重建期间不再轮询（重建完成后页面不会自动更新）")
    # ⑥ 前端：滞后列要解释「披露期内」（否则出现"最新 / 滞后 108 天"的自相矛盾观感）
    if "披露期内" not in ui or "expected_watermark" not in ui:
        p.append("data.html 滞后列没有解释披露延迟（fresh 但 lag_days>0 的行自相矛盾）")
    # ⑦ 构建器：期望水位判据在位（否则季报永远 lag，补完也一样）
    if "_expected_boundary(" not in builder or "def _settle_row(" not in builder:
        p.append("build_lake_matrix.py 没有按「期望水位」判定（季报会永远显示滞后）")
    _tail = builder.split("def _settle(out:", 1)[-1].split("def _settle_row(", 1)[0]
    if "_settle(out," in _tail:
        p.append("build_lake_matrix.py 里仍有绕过 _settle_row 的 _settle 直调（会漏掉 allowed_lag）")
    return p


def expectation_problems(cfg: dict, example: dict) -> list[str]:
    """★R355：`expectation.report_lag_days` 必须覆盖所有 display 行的粒度，且两份 yaml 逐键对等。"""
    p: list[str] = []
    ex, ex2 = cfg.get("expectation"), example.get("expectation")
    if not isinstance(ex, dict):
        p.append("config/data_coverage.yaml 缺 expectation 段（季报/月报会永远显示滞后）")
        return p
    if ex != ex2:
        p.append("`.example` 的 expectation 与真实 yaml 不一致（AGENTS.md 铁律第 3 条）")
    rag = ex.get("report_lag_days")
    if not isinstance(rag, dict):
        p.append("expectation.report_lag_days 不是映射")
        return p
    for k, v in rag.items():
        try:
            if int(v) < 0:
                p.append("expectation.report_lag_days[%r] 为负（%s）" % (k, v))
        except Exception:                                      # noqa: BLE001
            p.append("expectation.report_lag_days[%r] 不是整数（%r）" % (k, v))
    disp = cfg.get("display") or {}
    grads = {str(r.get("granularity") or "") for r in disp.values() if isinstance(r, dict)}
    miss = sorted(g for g in grads if g and g not in rag)
    if miss:
        p.append("display 里这些粒度没有对应 report_lag_days：%s（会按 0 处理）" % miss)
    ov = ex.get("overrides") or {}
    bad = sorted(set(ov) - set(disp))
    if bad:
        p.append("expectation.overrides 指向不存在的 display 键：%s" % bad)
    return p


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def keyset(cfg):
    """datasets[] + event_series + live_api 的 key 集（与 build_lake_matrix.py 同源逻辑）"""
    ks = set()
    for e in cfg.get("datasets") or []:
        if isinstance(e, dict) and e.get("key"):
            ks.add(str(e["key"]))
    ev = cfg.get("event_series")
    if isinstance(ev, dict):
        ks.add(str(ev.get("key") or "event_series"))
    elif isinstance(ev, list):
        for e in ev:
            if isinstance(e, dict) and e.get("key"):
                ks.add(str(e["key"]))
    for e in cfg.get("live_api") or []:
        if isinstance(e, dict) and e.get("key"):
            ks.add(str(e["key"]))
    return ks


def problems(cfg):
    """纯函数：返回问题清单（A 反证复用同一把尺子）"""
    probs = []
    ks, disp = keyset(cfg), (cfg.get("display") or {})
    miss = sorted(ks - set(disp))
    extra = sorted(set(disp) - ks)
    if miss:
        probs.append("display 缺 %d 条: %s" % (len(miss), miss[:4]))
    if extra:
        probs.append("display 多 %d 条: %s" % (len(extra), extra[:4]))
    vocab = cfg.get("semantics_vocab") or {}
    hmodes = cfg.get("heat_modes") or {}
    layers = {x.get("id") for x in (cfg.get("layers") or []) if isinstance(x, dict)}
    bad = []
    for k, v in sorted(disp.items()):
        if not isinstance(v, dict):
            bad.append("%s: 不是映射" % k)
            continue
        if v.get("semantics") not in vocab:
            bad.append("%s.semantics=%r" % (k, v.get("semantics")))
        if v.get("heat_mode") not in hmodes:
            bad.append("%s.heat_mode=%r" % (k, v.get("heat_mode")))
        if v.get("layer") not in layers:
            bad.append("%s.layer=%r" % (k, v.get("layer")))
        if v.get("row_count") not in ("auto", "skip"):
            bad.append("%s.row_count=%r" % (k, v.get("row_count")))
        cd = v.get("cadence_days")
        if not isinstance(cd, int) or isinstance(cd, bool) or cd <= 0:
            bad.append("%s.cadence_days=%r" % (k, cd))
        if not v.get("granularity"):
            bad.append("%s.granularity 空" % k)
    if bad:
        probs.append("取值非法 %d 条: %s" % (len(bad), bad[:4]))
    return probs


def legend_codes(cfg):
    return [e.get("code") for e in ((cfg.get("lake_overview") or {}).get("legend") or [])
            if isinstance(e, dict)]


def load(path):
    return yaml.safe_load(io.open(path, encoding="utf-8-sig").read()) or {}


def refill_problems(cfg, task_names):
    r"""纯函数：`refill` 段（数据层「补下载」通道，★R347）的问题清单。

    `task_names` = `config/tasks.yaml` 的任务名集合。
    要防住的错法（每一种都会让页面上的「补下载」按钮**可点但起不来**，或干脆不存在）：
      · 新登记数据集忘了给 refill 条目（反之多一条则页面不会显示，属于死配置）；
      · 一条里同时写了 task 和 cmd（到底跑哪个？接口只会按 task 优先 —— 静默丢掉 cmd 最危险）；
      · task 名拼错 / 指向一个**没有计划任务**的脚本 ⇒ 后端起不来（这是最像"按了没反应"的错法）；
      · cmd[0] 写成绝对路径或仓外路径（接口会拒绝执行）；
      · unavailable 只写了个空串（页面只剩一个没有原因的灰按钮）。
    """
    probs = []
    rf = cfg.get("refill")
    if not isinstance(rf, dict):
        return ["refill 段缺失或不是映射"]
    ks = keyset(cfg)
    miss = sorted(ks - set(rf))
    extra = sorted(set(rf) - ks)
    if miss:
        probs.append("refill 缺 %d 条: %s" % (len(miss), miss[:4]))
    if extra:
        probs.append("refill 多 %d 条: %s" % (len(extra), extra[:4]))
    bad = []
    for k, v in sorted(rf.items()):
        if not isinstance(v, dict):
            bad.append("%s: 不是映射" % k)
            continue
        ch = [c for c in ("task", "cmd", "unavailable") if v.get(c)]
        if len(ch) != 1:
            bad.append("%s: 通道必须恰好一种（task|cmd|unavailable），实际 %s" % (k, ch or "一种都没有"))
            continue
        if ch[0] == "task":
            if str(v["task"]) not in task_names:
                bad.append("%s.task=%r 不在 tasks.yaml 清单里（按钮会可点但后端起不来）" % (k, v["task"]))
        elif ch[0] == "cmd":
            seq = v.get("cmd")
            if (not isinstance(seq, list) or not seq
                    or not all(isinstance(x, (str, int, float)) for x in seq)):
                bad.append("%s.cmd 必须是「脚本 + 参数」的非空列表" % k)
            else:
                rel = str(seq[0])
                if not rel.startswith("data/"):
                    bad.append("%s.cmd[0]=%r 必须是仓内 data/ 下的相对路径" % (k, rel))
        else:
            if not str(v.get("unavailable") or "").strip():
                bad.append("%s.unavailable 文案为空（页面会只剩没有原因的灰按钮）" % k)
    if bad:
        probs.append("通道非法 %d 条: %s" % (len(bad), bad[:4]))
    return probs


def batch_problems(api, route, ui):
    r"""纯函数：「滞后项一键补下载」（★R348）+「数据层不折叠」的问题清单。

    要防住的错法（每一种都会让「一键」这个按钮失效，或让它变成危险操作）：
      · 后端只有逐行 lake_refill，没有批次端点 / 路由 ⇒ 页面按钮 404（死配置）；
      · 页面把「数据层」又折起来（`<details class="lk-layer">`）⇒ 违背本轮需求
        「所有数据层不折叠，完全展示每个数据集」；
      · 批次改成**并发**拉起（一次点起 N 个下载进程同时打这台 NAS）⇒ 人为制造 R347 现场
        那种盘面争用（daily_bar 单行 751s、其余 19 行被饿死）；断言「补下载 worker」线程必须恰为 1；
      · 批次不等上一项跑完 ⇒ 顺序队列名存实亡（还是并发）；
      · **不同尺**：后端候选集不是 lag+stale，或页面「滞后」指标不从 lag+stale 算
        ⇒ 按钮上写的数字与它真去补的那批数据集不是同一批；
      · 进度回传断链：接口不下发 refill_batch / 页面不渲染它 ⇒ 一键点完是个黑盒。
    """
    probs = []
    for _name, _txt in (("api", api), ("route", route), ("ui", ui)):
        if not _txt:
            probs.append("%s 源码读不到" % _name)
    if probs:
        return probs
    if "def lake_refill_batch(" not in api or "def refill_batch_state(" not in api:
        probs.append("live_api.py 缺 lake_refill_batch / refill_batch_state（批次端点不存在）")
    if 'path == "/api/live/lake_refill_batch"' not in route:
        probs.append("deck_server.py 缺 /api/live/lake_refill_batch 路由（页面会 404）")
    if "data-lkrefillall" not in ui or "/api/live/lake_refill_batch" not in ui:
        probs.append("data.html 缺「一键补下载」按钮或其端点（一键功能不存在）")
    if '<details class="lk-layer"' in ui:
        probs.append('data.html 又把数据层折起来了（<details class="lk-layer">）—— 违背「不折叠」')
    if "lk-layer-hd" not in ui:
        probs.append("data.html 缺常显标题 .lk-layer-hd（折叠改常显没做完）")
    if "while time.time() - t0 < cap:" not in api:
        probs.append("live_api.py 的顺序队列缺「等上一项跑完」的等待循环（会退化成并发）")
    # ★R355：判据从"模块里 Thread( 恰好 1 处"收窄为"**补下载 worker** 恰 1 处" ——
    #   R355 新增了矩阵重建用的 watcher 守护线程（_matrix_watch，合法且必须），
    #   旧写法会把正常代码误判成"并发补下载"。真正要防的是"多项同时起"。
    _n_wk = api.count("_th.Thread(target=_refill_batch_worker")
    if _n_wk != 1:
        probs.append("补下载 worker 线程数不是 1（实测 %d）—— 一键补下载必须单项串行" % _n_wk)
    # ★R355：判据按 **_rb_lock 函数体**判 —— 文件里现在有两把 RLock（_mx_lock / _rb_lock），
    #   全局判定 `"_th.RLock()" in api` 会被矩阵锁放过，反证（A12）随之失效。
    _rb_fn = api.split("def _rb_lock():", 1)[-1].split("def refill_batch_state(", 1)[0]
    if "_th.RLock()" not in _rb_fn:
        probs.append("live_api.py 的批次状态锁不是 RLock —— lake_refill_batch 持锁时再调 "
                     "refill_batch_state() 会自死锁（2026-10-16 实测把 Deck 接口线程挂住、页面随之不可用）")
    if '("lag", "stale")' not in api:
        probs.append("live_api.py 的 lag 候选集不是 status ∈ lag/stale（与页面「滞后」指标不同尺）")
    if "Number(st.lag || 0) + Number(st.stale || 0)" not in ui:
        probs.append("data.html 的「滞后」指标不是 lag+stale（与后端候选集不同尺）")
    if 'out["refill_batch"]' not in api or "lkBatchLine(" not in ui:
        probs.append("一键补下载的进度回传断链（接口不下发 refill_batch 或页面不渲染）")
    return probs


def daily_update_problems(api, ui):
    r"""纯函数：「每日更新数据」按分类整合进「任务」页（★R349）的问题清单。

    要防住的错法（每一种都表现为"页面上少一段"或"按钮点了没反应"这类**静默缺陷**）：
      · 后端没把 `daily_update` 挂进 `live_task_console()` 的返回体 ⇒ 页面永远少一段，
        而接口本身仍然 200（最难自己发现的一类）；
      · 分类被**硬编码**在代码里（不从矩阵 `layers` 读）⇒ 加一层 / 改层名之后，
        「任务」页的分类与「数据湖概览」的分层对不上，且违背铁律 1（会变的东西必须放配置）；
      · 手动触发通道**不走 `refill_info()`** ⇒ 与「数据湖概览」逐行的「补下载」出现两套口径
        （同一个 key 在 A 页说"能补"、在 B 页说"不能补"）；
      · 页面只有分类标题没有逐项触发按钮（或反过来只有按钮没有渲染）⇒ 需求没落地；
      · 页面的标题 / 分类不是从接口下发（`esc(s(du.title))` / `esc(s(g.label))` 消失）
        ⇒ 标题与分类被写死在页面里，加一层就要改前端；
      · 新鲜度不走数据湖那套状态尺（`lkSt(r.status)`）⇒ 同一行的状态在两页显示不一致。
    """
    probs = []
    if not api or not ui:
        return ["源码读不到"]
    if "def _daily_update_console(" not in api:
        probs.append("live_api.py 缺 _daily_update_console()（「任务」页的「每日更新数据」分段不存在）")
    if 'out["daily_update"] = _daily_update_console()' not in api:
        probs.append('live_task_console() 没把 "daily_update" 挂进返回体 ⇒ 页面拿不到这一段（静默缺失）')
    if 'for L in (data.get("layers") or []):' not in api:
        probs.append("分类不是从矩阵 layers 读的（把分类硬编码 = 违背「配置驱动 / 页面零硬编码」）")
    if "refill_info(" not in api:
        probs.append("手动触发通道没走 refill_info() ⇒ 与「数据湖概览」的「补下载」会出现两套口径")
    if "data-lkupdall" not in ui or "/api/live/lake_refill_batch" not in ui:
        probs.append("data.html 缺分类级「更新本类」按钮或它的批次端点")
    if "data-lkrefill" not in ui or "'/api/live/lake_refill'" not in ui:
        probs.append("data.html 缺逐项「手动触发」按钮或它的单 key 端点")
    if "d.daily_update" not in ui or "du.groups" not in ui:
        probs.append("data.html 没渲染 daily_update（接口下发了、页面不显示）")
    if "esc(s(g.label))" not in ui:
        probs.append("页面分类标题不是接口下发（分类硬编码在页面里）")
    if "lkSt(r.status)" not in ui:
        probs.append("页面没有用数据湖那套状态尺（lkSt）渲染每日更新项的新鲜度")
    return probs


def refill_stage_problems(api, ui):
    """★R351：一键补下载队列的**终止状态分档**（跑了 / 部分 / 仍在跑 / 真失败）。

    现场（m01648）：`finance_report` 超 1800s 等待窗口被记成 failed，而它仍在后台跑；
    用户因此去查一个其实正常工作的任务。判据全部锚在**整句源码**上（不用关键字，避免误判）。
    """
    if not api or not ui:
        return ["源码读不到"]
    probs = []
    if "_REFILL_PARTIAL_RC" not in api:
        probs.append("live_api.py 缺 _REFILL_PARTIAL_RC（rc=6「设计内部分完成」没有判定依据）")
    for _b in ('"partial": []', '"still_running": []'):
        if _b not in api:
            probs.append("_REFILL_BATCH 缺 %s 桶（四档语义无处落账）" % _b)
    if 'elif rc in _REFILL_PARTIAL_RC:' not in api:
        probs.append("rc=6 没有走 partial 分支（会被当成真失败）")
    if 'st["partial"].append(rec)' not in api:
        probs.append("partial 桶没有被写入（分支写了、账没记）")
    if api.count('st["still_running"].append(rec)') < 2:
        probs.append("「等待窗口内没结束」或「锁释放但无结束记录」没有单列 still_running ⇒ 会被误报成失败"
                     "（R350 现场 finance_report 即如此）")
    if "锁已释放但台账没有结束记录" not in api:
        probs.append("「锁已释放但台账无结束记录」没有归入 still_running（无法断定成败却报失败）")
    for _f in ("n_partial", "n_still_running"):
        if _f not in api:
            probs.append("refill_batch_state() 没回传 %s ⇒ 页面无法分档显示" % _f)
        if _f not in ui:
            probs.append("data.html 的 lkBatchLine 没渲染 %s（后端分了档、页面看不见）" % _f)
    if "仍在后台跑" not in ui:
        probs.append("页面缺「仍在后台跑」文案 ⇒ 用户仍会把它读成失败")
    return probs


print("== R163 组：「数据湖概览」展示元数据 ==")

# ── A 反证 ────────────────────────────────────────────────────────────────
print("-- A 反证 --")
_good = {"datasets": [{"key": "a"}, {"key": "b"}],
         "semantics_vocab": {"append": "x"}, "heat_modes": {"by_date": "y"},
         "layers": [{"id": "market"}],
         "display": {"a": {"layer": "market", "granularity": "日", "semantics": "append",
                           "cadence_days": 5, "heat_mode": "by_date", "row_count": "auto"},
                     "b": {"layer": "market", "granularity": "日", "semantics": "append",
                           "cadence_days": 5, "heat_mode": "by_date", "row_count": "auto"}}}
check("A0 合成的好配置必须判干净（否则下面三条反证无意义）", problems(_good) == [], problems(_good))
_d1 = {"datasets": [{"key": "a"}, {"key": "b"}], **{k: v for k, v in _good.items() if k != "datasets"}}
_d1["display"] = {"a": _good["display"]["a"]}
check("A1 合成「少一条 display」必须被检出", any("缺" in p for p in problems(_d1)), problems(_d1))
_d2 = dict(_good)
_d2["display"] = dict(_good["display"], c={"layer": "market", "granularity": "日", "semantics": "append",
                                           "cadence_days": 5, "heat_mode": "by_date", "row_count": "auto"})
check("A2 合成「多一条 display」必须被检出", any("多" in p for p in problems(_d2)), problems(_d2))
_d3 = dict(_good)
_d3["display"] = dict(_good["display"])
_d3["display"]["a"] = dict(_good["display"]["a"], semantics="appendd")
check("A3 合成「语义拼错」必须被检出", any("取值非法" in p for p in problems(_d3)), problems(_d3))

# ── A4-A7 refill 反证（★R347：同一把尺子 —— 合成的坏补下载配置必须被检出）──────────────
_g_rf = dict(_good)
_g_rf["refill"] = {"a": {"cmd": ["data/build_lake_matrix.py"]}, "b": {"task": "T1"}}
check("A4 合成的好 refill 必须判干净（否则下面三条反证无意义）",
      refill_problems(_g_rf, {"T1"}) == [], refill_problems(_g_rf, {"T1"}))
_d4 = dict(_g_rf)
_d4["refill"] = {"a": {"cmd": ["data/build_lake_matrix.py"]}}
check("A5 合成「refill 少一条」必须被检出",
      any("缺" in p for p in refill_problems(_d4, {"T1"})), refill_problems(_d4, {"T1"}))
_d5 = dict(_g_rf)
_d5["refill"] = dict(_g_rf["refill"], b={"task": "NoSuchTask"})
check("A6 合成「task 名不在 tasks.yaml 清单里」必须被检出",
      any("不在" in p for p in refill_problems(_d5, {"T1"})), refill_problems(_d5, {"T1"}))
_d6 = dict(_g_rf)
_d6["refill"] = {"a": {"cmd": ["data/build_lake_matrix.py"], "task": "T1"}, "b": {"task": "T1"}}
check("A7 合成「一条同时给了 cmd 和 task」必须被检出",
      any("恰好一种" in p for p in refill_problems(_d6, {"T1"})), refill_problems(_d6, {"T1"}))

# ── A8-A11 「一键补下载」反证（★R348：篡改**真实源码**，证明这把尺子有牙）─────────────
print("-- A8-A11 一键补下载（真实源码篡改）--")
_api_r = io.open(BASE / "deck" / "live_api.py", encoding="utf-8-sig", errors="ignore").read()
_ds_r = io.open(BASE / "deck" / "deck_server.py", encoding="utf-8-sig", errors="ignore").read()
_ui_r = io.open(BASE / "ui_v2" / "pages" / "data.html", encoding="utf-8-sig", errors="ignore").read()
_bp0 = batch_problems(_api_r, _ds_r, _ui_r)
check("A8 真实源码必须判干净（否则下面三条反证无意义）", _bp0 == [], _bp0[:2])
_bp1 = batch_problems(_api_r.replace("def lake_refill_batch(", "def lake_refill_batchX(", 1), _ds_r, _ui_r)
check("A9 抽掉批次端点 ⇒ 必须被检出", any("批次端点" in p for p in _bp1), _bp1[:2])
_bp2 = batch_problems(_api_r.replace("while time.time() - t0 < cap:", "while False:", 1), _ds_r, _ui_r)
check("A10 抽掉「等上一项跑完」的等待循环 ⇒ 必须被检出", any("等待循环" in p for p in _bp2), _bp2[:2])
_bp3 = batch_problems(
    _api_r, _ds_r,
    _ui_r.replace('<div class="lk-layer"><div class="lk-layer-hd">',
                  '<details class="lk-layer" open><summary>', 1))
check("A11 把数据层折回去 ⇒ 必须被检出", any("折起来" in p for p in _bp3), _bp3[:2])
# ★R355：不能只替换第一处 —— 文件里现在有**两把** RLock（_mx_lock / _rb_lock），
#   只改第一处会打到矩阵锁上，批次锁仍是 RLock ⇒ 反证失效（漏报）。按 _rb_lock 的函数体定位。
_rb_body = _api_r.split("def _rb_lock():", 1)[-1].split("def refill_batch_state(", 1)[0]
_bp4 = batch_problems(_api_r.replace(_rb_body, _rb_body.replace("_th.RLock()", "_th.Lock()"), 1),
                      _ds_r, _ui_r)
check("A12 把批次状态锁改成普通 Lock（自死锁写法）⇒ 必须被检出",
      any("RLock" in p for p in _bp4), _bp4[:2])

# ── A13-A15 「每日更新数据」整合进「任务」页反证（★R349）────────────────────────────
print("-- A13-A15 每日更新数据（真实源码篡改）--")
_du0 = daily_update_problems(_api_r, _ui_r)
check("A13 真实源码必须判干净（否则下面两条反证无意义）", _du0 == [], _du0[:2])
_du1 = daily_update_problems(
    _api_r.replace('out["daily_update"] = _daily_update_console()', "pass", 1), _ui_r)
check("A14 不把 daily_update 挂进任务接口 ⇒ 必须被检出",
      any("挂进返回体" in p for p in _du1), _du1[:2])
_du2 = daily_update_problems(
    _api_r.replace('for L in (data.get("layers") or []):', 'for L in ([{"id": "market"}]):', 1), _ui_r)
check("A15 把分类硬编码（不从矩阵 layers 读）⇒ 必须被检出",
      any("硬编码" in p for p in _du2), _du2[:2])

# ── A16-A19 终止状态分档反证（★R351：篡改真实源码，证明这把尺子有牙）──────────────────
print("-- A16-A19 一键补下载终止状态分档（真实源码篡改）--")
_st0 = refill_stage_problems(_api_r, _ui_r)
check("A16 真实源码必须判干净（否则下面三条反证无意义）", _st0 == [], _st0[:2])
_st1 = refill_stage_problems(_api_r.replace('st["still_running"].append(rec)', 'st["failed"].append(rec)'), _ui_r)
check("A17 把「等待窗口内没结束」又塞回 failed（R350 的原缺陷）⇒ 必须被检出",
      any("误报成失败" in p for p in _st1), _st1[:2])
_st2 = refill_stage_problems(_api_r.replace("elif rc in _REFILL_PARTIAL_RC:", "elif False:", 1), _ui_r)
check("A18 rc=6 不再走 partial 分支（与真失败混桶）⇒ 必须被检出",
      any("partial 分支" in p for p in _st2), _st2[:2])
_st3 = refill_stage_problems(_api_r, _ui_r.replace("n_still_running", "nStill", 1))
check("A19 页面不渲染「仍在跑」档（后端分了档、用户看不见）⇒ 必须被检出",
      any("n_still_running" in p for p in _st3), _st3[:2])

# ── B 真实配置 ────────────────────────────────────────────────────────────
print("-- B 真实配置 --")
REAL_CFG = load(REAL)
EXAMPLE_CFG = load(EXAMPLE)
_ok_shape = isinstance(REAL_CFG, dict) and isinstance(EXAMPLE_CFG, dict)
check("B1 两个 yaml 都能解析成映射，且五个段全在",
      _ok_shape and all(s in REAL_CFG for s in SECTIONS) and all(s in EXAMPLE_CFG for s in SECTIONS),
      "真实缺=%s 模板缺=%s" % ([s for s in SECTIONS if s not in REAL_CFG],
                              [s for s in SECTIONS if s not in EXAMPLE_CFG]))

_ks, _dp = keyset(REAL_CFG), set(REAL_CFG.get("display") or {})
check("B2 display 与 datasets[]+event_series+live_api 双向一一对应",
      not (_ks - _dp) and not (_dp - _ks) and len(_ks) >= 20,   # ★R421：下限代替写死条数（等价性由双向差集保证）
      "key=%d display=%d 缺=%s 多=%s" % (len(_ks), len(_dp), sorted(_ks - _dp)[:4], sorted(_dp - _ks)[:4]))

_p = problems(REAL_CFG)
check("B3 display 每条取值命中词表", not _p, _p[:2])

_codes = legend_codes(REAL_CFG)
check("B4 legend 码值恰为 {0,1,2,3,4} 且无重复",
      sorted(_codes) == [0, 1, 2, 3, 4] and all(e.get("label") for e in REAL_CFG["lake_overview"]["legend"]),
      "codes=%s" % _codes)

_lo = REAL_CFG.get("lake_overview") or {}
_need = ("matrix", "max_days", "default_days", "stale_grace_days", "heavy_row_count",
         "budget_s", "anchor_dataset", "legend")
_src = io.open(BUILDER, encoding="utf-8-sig", errors="ignore").read() if BUILDER.exists() else ""
_m_max = re.search(r"^DEFAULT_MAX_DAYS\s*=\s*(\d+)", _src, re.M)
_m_bud = re.search(r"^DEFAULT_BUDGET_S\s*=\s*([\d.]+)", _src, re.M)
_const = re.search(r"C_OUTSIDE,\s*C_COVERED,\s*C_GAP,\s*C_CADENCE,\s*C_NONE\s*=\s*(\d+),\s*(\d+),\s*(\d+),\s*(\d+),\s*(\d+)", _src)
check("B5 lake_overview 必备键齐全且与 builder 常量对拍",
      all(k in _lo for k in _need)
      and _lo.get("default_days", 0) <= _lo.get("max_days", 0)
      and _m_max and int(_m_max.group(1)) == _lo.get("max_days")
      and _m_bud and float(_m_bud.group(1)) == float(_lo.get("budget_s"))
      and _const and [int(g) for g in _const.groups()] == [0, 1, 2, 3, 4],
      "缺=%s max_days=%s(builder %s) budget=%s(builder %s) C_*=%s"
      % ([k for k in _need if k not in _lo], _lo.get("max_days"), _m_max and _m_max.group(1),
         _lo.get("budget_s"), _m_bud and _m_bud.group(1), _const and _const.groups()))

_same = (keyset(EXAMPLE_CFG) == _ks and EXAMPLE_CFG.get("display") == REAL_CFG.get("display")
         and EXAMPLE_CFG.get("lake_overview") == REAL_CFG.get("lake_overview")
         and EXAMPLE_CFG.get("semantics_vocab") == REAL_CFG.get("semantics_vocab")
         and EXAMPLE_CFG.get("heat_modes") == REAL_CFG.get("heat_modes")
         and EXAMPLE_CFG.get("layers") == REAL_CFG.get("layers"))
check("B6 .example 与真实 yaml 逐键同构（AGENTS.md 铁律第 3 条）",
      _same and not problems(EXAMPLE_CFG),
      "key同=%s display同=%s lake同=%s problems=%s"
      % (keyset(EXAMPLE_CFG) == _ks, EXAMPLE_CFG.get("display") == REAL_CFG.get("display"),
         EXAMPLE_CFG.get("lake_overview") == REAL_CFG.get("lake_overview"), problems(EXAMPLE_CFG)[:1]))

_ts = io.open(TASKS, encoding="utf-8-sig", errors="ignore").read() if TASKS.exists() else ""
_task = re.search(r'script:\s*"data/build_lake_matrix\.py"', _ts)
check("B7 生产者任务已登记（tasks.yaml 指向 data/build_lake_matrix.py）", bool(_task),
      "命中=%s" % bool(_task))

# ── B8/B9 多载体 carriers（★2026-10-09 新增；本轮「缺漏的数据请补全」的直接产物） ──────────
# 为什么要有这两条：`minute_1m/5m` 的近期权威载体不是 minute.db，而是 data/minute/backfill 的
# 散 parquet + 供应商年度 zip（只登记 minute.db 会报出假缺口）；`fund_flow` 同理落在 moneyflow.db。
# 这些路径是**手写的** ⇒ 最容易出现的错法：kind 拼错、dir 写错一层、给 zip 打开 count_rows（要把
# 年度包全量解压才能读页脚）。形状与**路径存在性**都必须门禁，否则页面会静默少算/报假缺口。
_CKINDS = {"sqlite", "parquet_dir", "zip_dir"}
_WITH_CARRIERS = ("minute_1m", "minute_5m", "fund_flow", "lhb_gdhs_margin_dividend")
_dp_real = REAL_CFG.get("display") or {}
_src_kinds = re.search(r"CARRIER_KINDS\s*=\s*\(([^)]*)\)", _src)
_bad_c, _no_label, _n_car = [], [], 0
for _k, _v in sorted(_dp_real.items()):
    for _i, _c in enumerate((_v or {}).get("carriers") or []):
        _n_car += 1
        _tag = "%s.carriers[%d]" % (_k, _i)
        if not isinstance(_c, dict):
            _bad_c.append(_tag + " 不是映射")
            continue
        if _c.get("kind") not in _CKINDS:
            _bad_c.append("%s.kind=%r" % (_tag, _c.get("kind")))
        elif _c["kind"] == "sqlite":
            if not (_c.get("db") and _c.get("table") and _c.get("date_col")):
                _bad_c.append(_tag + " sqlite 缺 db/table/date_col")
        elif not _c.get("dir"):
            _bad_c.append(_tag + " 缺 dir")
        if not _c.get("label"):
            _no_label.append(_tag)
        # ★R708：count_rows 新增第三态 "cached"（重表只读预热缓存）；dates 仍必须是 bool
        if "count_rows" in _c and not (_c["count_rows"] in (True, False, "cached")):
            _bad_c.append("%s.count_rows 必须是 bool 或 'cached'" % _tag)
        if "dates" in _c and not isinstance(_c["dates"], bool):
            _bad_c.append("%s.dates 必须是 bool" % _tag)
check("B8 carriers 形状合法（kind/必填字段/bool）且 builder 的 CARRIER_KINDS 与本守卫一致"
      "（载体 %d 个，声明行 %d 条）" % (_n_car, len(_dp_real)),
      not _bad_c and not _no_label and _n_car >= 11
      and all(k in _dp_real and (_dp_real[k] or {}).get("carriers") for k in _WITH_CARRIERS)
      and bool(_src_kinds)
      and set(x.strip().strip("\"'") for x in _src_kinds.group(1).split(",") if x.strip()) == _CKINDS,
      "问题=%s 缺 label=%s builder=%s" % (_bad_c[:3], _no_label[:2], _src_kinds and _src_kinds.group(1)))

_missing_dirs = []
for _k, _v in sorted(_dp_real.items()):
    for _c in (_v or {}).get("carriers") or []:
        if isinstance(_c, dict) and _c.get("kind") in ("parquet_dir", "zip_dir"):
            if not (BASE / str(_c.get("dir"))).exists():
                _missing_dirs.append("%s: %s" % (_k, _c.get("dir")))
check("B9 carriers 里声明的 parquet_dir / zip_dir 在本机**真实存在**（防手滑路径）",
      not _missing_dirs, _missing_dirs)

# ── B10-B13 refill 补下载通道（★2026-10-15 R347：数据层每一行的「补下载」） ────────────
# 为什么必须门禁：这一段的每一种错法都表现为「按钮点了没反应 / 按钮不见了」，而这正是
# 用户看得见、却最难自己诊断的一类缺陷 —— 配置错必须在这里红，不能等用户点。
_tcfg = load(TASKS)
_task_names = {str(x.get("name")) for x in (_tcfg.get("tasks") or []) if isinstance(x, dict)}
_rp = refill_problems(REAL_CFG, _task_names)
check("B10 refill 与 20 个数据集 key 一一对应，通道合法，task 名都在 tasks.yaml 清单里",
      not _rp and len(REAL_CFG.get("refill") or {}) >= 20,   # ★R421：下限代替写死条数
      "%s n=%d tasks.yaml=%d" % (_rp[:2], len(REAL_CFG.get("refill") or {}), len(_task_names)))

_rf_cmd = [str(v["cmd"][0]) for v in (REAL_CFG.get("refill") or {}).values()
           if isinstance(v, dict) and v.get("cmd") and isinstance(v["cmd"], list)]
_missing_script = [x for x in sorted(set(_rf_cmd)) if not (BASE / x).exists()]
check("B11 refill.cmd 声明的脚本在本机**真实存在**（防手滑路径）",
      not _missing_script, _missing_script[:4])

check("B12 .example 的 refill 段与真实 yaml 全等（AGENTS.md 铁律第 3 条）",
      EXAMPLE_CFG.get("refill") == REAL_CFG.get("refill"),
      "example n=%d real n=%d" % (len(EXAMPLE_CFG.get("refill") or {}), len(REAL_CFG.get("refill") or {})))

# 端到端三方对拍：配置里有通道 ≠ 页面有按钮 ≠ 路由存在 —— 三者必须同时成立，
# 否则就是"死配置"（配置写了、页面没按钮；或按钮可点、后端 404）。
_deck_src = io.open(BASE / "deck" / "deck_server.py", encoding="utf-8-sig", errors="ignore").read()
_api_src = io.open(BASE / "deck" / "live_api.py", encoding="utf-8-sig", errors="ignore").read()
_ui_src = io.open(BASE / "ui_v2" / "pages" / "data.html", encoding="utf-8-sig", errors="ignore").read()
_route = 'path == "/api/live/lake_refill"' in _deck_src
_fn = ("def lake_refill(" in _api_src) and ("def refill_info(" in _api_src)
_btn = ("data-lkrefill" in _ui_src) and ("/api/live/lake_refill" in _ui_src)
check("B13 路由 / 接口 / 页面按钮三处同时存在（否则「补下载」是死配置）",
      _route and _fn and _btn, "route=%s api=%s ui=%s" % (_route, _fn, _btn))

# ── B14-B16 滞后项「一键补下载」（★2026-10-16 R348）──────────────────────────────────
# 用户需求：① 所有数据层不折叠、完全展示每个数据集；② 滞后项一键补下载。
# 为什么必须门禁：这条链比 R347 更长（配置 → 候选集 → 顺序队列 → 每项复用 lake_refill →
# 进度回传 → 页面渲染），任何一环断了都表现为「按钮点了没反应 / 进度看不见 / NAS 被并发拖死」。
_bp = batch_problems(_api_src, _deck_src, _ui_src)
check("B14 一键补下载三处接线齐 + 数据层不折叠 + 顺序队列（不并发）", not _bp, _bp[:2])
check("B15 「滞后」同一把尺（后端候选 lag+stale ⇄ 页面指标 lag+stale）",
      '("lag", "stale")' in _api_src and "Number(st.lag || 0) + Number(st.stale || 0)" in _ui_src,
      "api=%s ui=%s" % ('("lag", "stale")' in _api_src,
                        "Number(st.lag || 0) + Number(st.stale || 0)" in _ui_src))
check("B16 一键补下载的进度回传 / 页面渲染都在（否则一键点是黑盒）",
      'out["refill_batch"]' in _api_src and "lkBatchLine(" in _ui_src and "refill_batch" in _ui_src,
      "api=%s ui=%s" % ('out["refill_batch"]' in _api_src, "lkBatchLine(" in _ui_src))

# ── B17-B18 「每日更新数据」整合进「任务」页（★2026-10-16 R349）──────────────────────
# 用户需求：「将每日更新数据分类整合到『任务』中，支持手动触发。」
# 为什么必须门禁：这一段是**三份真源的汇合点** —— 矩阵的新鲜度（status/watermark）＋
#   `config/data_coverage.yaml::layers` 的分类 ＋ 同一文件的 `::refill` 触发通道。
#   任何一处接线断了都表现为"页面少一段"或"按钮点了没反应"，都是静默缺陷。
_dup = daily_update_problems(_api_src, _ui_src)
check("B17 「任务」页每日更新数据：分类接口下发 + 逐项手动触发 + 分类级批量，三处接线齐",
      not _dup, _dup[:2])
check("B18 标题/分类都由接口下发（页面零硬编码），且两份真源都指回 config/data_coverage.yaml",
      ("config/data_coverage.yaml::refill" in _api_src
       and "config/data_coverage.yaml::layers" in _api_src
       and "esc(s(du.title))" in _ui_src
       and "esc(s(g.label))" in _ui_src),
      "refill=%s layers=%s title=%s label=%s" % (
          "config/data_coverage.yaml::refill" in _api_src,
          "config/data_coverage.yaml::layers" in _api_src,
          "esc(s(du.title))" in _ui_src, "esc(s(g.label))" in _ui_src))

# ── B19-B20 一键补下载的终止状态分档（★R351）────────────────────────────────────────
# 现场（m01648）：业主真点了一次 10 项的一键补下载，finance_report 超 1800s 等待窗口被记成
# failed（其实仍在后台跑）、quality rc=1 才是真失败 ⇒ 两者混桶，用户会去查一个正常工作的任务。
_stp = refill_stage_problems(_api_src, _ui_src)
check("B19 一键补下载终止状态四档（跑了 / 部分 rc=6 / 仍在跑 / 真失败）都在",
      not _stp, _stp[:2])
check("B20 页面渲染「部分完成」与「仍在后台跑」两档（后端分档必须看得见）",
      ("n_partial" in _ui_src and "n_still_running" in _ui_src and "仍在后台跑" in _ui_src),
      "n_partial=%s n_still=%s 文案=%s" % ("n_partial" in _ui_src,
                                          "n_still_running" in _ui_src,
                                          "仍在后台跑" in _ui_src))

# ── B21-B24 补下载后自动重建矩阵（★R355）────────────────────────────────────────
# 现场（m03187）：业主「经过多轮一键补下载但状态没有任何变化」—— 数据早已补到库，
# 页面读的 matrix 却是 21.9 小时前的快照（只有 20:10 的计划任务会重建）。
# 同时修掉「季报永远 lag」：判据从"水位==anchor"改成"水位>=已到期应披露的期次边界"。
_bld_src = io.open(BUILDER, encoding="utf-8-sig", errors="ignore").read() if BUILDER.exists() else ""
_mx = matrix_rebuild_problems(_api_src, _ui_src, _bld_src)
check("B21 补下载收尾自动重建矩阵：后端三处触发 + detached + 快照下发 + 页面三档文案/轮询", not _mx, _mx[:2])
check("B22 季报/月报按「期望水位」判 fresh（不再要求水位==最新交易日）",
      ("_expected_boundary(" in _bld_src and "_settle_row(" in _bld_src
       and "_DEFAULT_REPORT_LAG" in _bld_src and "allowed_lag" in _bld_src),
      "expected=%s settle_row=%s default=%s allowed=%s" % (
          "_expected_boundary(" in _bld_src, "_settle_row(" in _bld_src,
          "_DEFAULT_REPORT_LAG" in _bld_src, "allowed_lag" in _bld_src))
_ex_p = expectation_problems(REAL_CFG, EXAMPLE_CFG)
check("B23 expectation.report_lag_days 覆盖全部粒度、非负、两份 yaml 对等、overrides 合法", not _ex_p, _ex_p[:2])
_rag = ((REAL_CFG.get("expectation") or {}).get("report_lag_days") or {})
check("B24 披露延迟口径本身合理（季 45 / 月 20 / 日 0；季>=月>=日）",
      int(_rag.get("季", -1)) == 45 and int(_rag.get("月", -1)) == 20
      and int(_rag.get("日", -1)) == 0
      and int(_rag.get("季", 0)) >= int(_rag.get("月", 0)) >= int(_rag.get("日", 0)),
      _rag)

# ── A20-A25 矩阵重建反证（★R355：篡改真实源码，证明这把尺子有牙）──────────────────
print("-- A20-A25 补下载后自动重建矩阵（真实源码篡改）--")
_mx0 = matrix_rebuild_problems(_api_src, _ui_src, _bld_src)
check("A20 真实源码必须判干净（否则下面五条反证无意义）", _mx0 == [], _mx0[:2])
_mx1 = matrix_rebuild_problems(_api_src.replace('_matrix_rebuild_async("refill_batch:%d 项" % len(keys))', "pass", 1),
                               _ui_src, _bld_src)
check("A21 批次收尾不重建矩阵（R355 的原缺陷）⇒ 必须被检出",
      any("旧快照" in x for x in _mx1), _mx1[:2])
_mx2 = matrix_rebuild_problems(_api_src.replace('snap["matrix"] = _matrix_build_state()', "pass", 1),
                               _ui_src, _bld_src)
check("A22 快照不下发 matrix ⇒ 必须被检出", any("matrix 字段" in x for x in _mx2), _mx2[:2])
_mx3 = matrix_rebuild_problems(_api_src, _ui_src.replace("_rb.running || _mxRunning", "_rb.running", 1),
                               _bld_src)
check("A23 页面在重建期间停止轮询 ⇒ 必须被检出",
      any("不再轮询" in x for x in _mx3), _mx3[:2])
_mx4 = matrix_rebuild_problems(_api_src, _ui_src, _bld_src.replace("def _settle_row(", "def _settle_rowX(", 1))
check("A24 构建器绕过 _settle_row（丢 allowed_lag）⇒ 必须被检出",
      any("永远显示滞后" in x for x in _mx4), _mx4[:2])
_ex_bad = {"expectation": {"report_lag_days": {"季": 45}, "overrides": {"nope": 1}},
           "display": {"a": {"granularity": "季"}, "b": {"granularity": "月"}}}
_ex_bad2 = {"expectation": {"report_lag_days": {"季": 45}}, "display": {"a": {"granularity": "季"}}}
_p_ex = expectation_problems(_ex_bad, _ex_bad2)
check("A25 合成「月粒度没有 report_lag_days + overrides 指向不存在的键 + 两份不一致」必须被检出",
      (any("月" in x for x in _p_ex) and any("overrides" in x for x in _p_ex)
       and any("不一致" in x for x in _p_ex)), _p_ex[:3])

# ── C1-C9 行数完整性 / 注记可读性（★2026-11-28 R708）────────────────────────────
# 用户报障：数据湖概览的说明区里，分钟行把同一个载体印两遍、一条注记 1,500+ 字；
# 且 label 里写死「26 GB」，与实测 51.22 GB 矛盾；多张表显示「未计数 / 未实查」。
# 根因三层：① 注记把 carriers_detail 与 rows_partial_note 各展开一遍；
#   ② `SELECT MIN(c), MAX(c)` 合成一条会让索引退化成全索引扫描（47s → 两个 0.0s）；
#   ③ 索引其实早已建好，`dates: false` 与「无索引」是过期判断。
print("-- C1-C9 行数完整性 / 注记可读性 --")
_labels = [str(c.get("label") or "") for _v in (_dp_real or {}).values()
           for c in ((_v or {}).get("carriers") or []) if isinstance(c, dict)]
_hard_size = [x for x in _labels if re.search(r"\d+(?:\.\d+)?\s*(?:GB|TB)", x)]
check("C1 载体 label 不得写死 GB/TB 体积（会随数据增长过期，实测 26 GB→51.22 GB）",
      not _hard_size, _hard_size[:3])

_m1 = ((_dp_real.get("minute_1m") or {}).get("carriers") or [{}])[0]
_m5 = ((_dp_real.get("minute_5m") or {}).get("carriers") or [{}])[0]
check("C2 minute 的 sqlite 载体恢复日期探测 + 行数走缓存（索引早已存在）",
      _m1.get("count_rows") == "cached" and _m1.get("dates") is not False
      and _m5.get("count_rows") == "cached" and _m5.get("dates") is not False
      and "无索引" not in str(_m1.get("label")),
      "1m=%s/%s 5m=%s/%s" % (_m1.get("count_rows"), _m1.get("dates"),
                             _m5.get("count_rows"), _m5.get("dates")))

_ev = _dp_real.get("lhb_gdhs_margin_dividend") or {}
_ev_c = _ev.get("carriers") or []
check("C3 事件序列四源全部实查行数，且汇总行不计入总计（不重复算两遍）",
      _ev.get("counts_in_total") is False and len(_ev_c) == 4
      and all(c.get("count_rows") is True for c in _ev_c),
      "counts_in_total=%s n=%d cr=%s" % (_ev.get("counts_in_total"), len(_ev_c),
                                         [c.get("count_rows") for c in _ev_c]))

_big5 = ("valuation_daily_ext", "tick_snapshot", "moneyflow_daily_reg",
         "free_holders_ext", "mf_stock_daily_ext")
_not_auto = [k for k in _big5 if (_dp_real.get(k) or {}).get("row_count") != "auto"]
check("C4 五张大表全部改为实查行数（不再留空/靠整库口径）", not _not_auto, _not_auto)

check("C5 builder 把 MIN/MAX 拆成两条 SQL（合成写法会退化成 47s 全索引扫描）",
      "_min_max(" in _bld_src
      and 'SELECT MIN("{dcol}"), MAX' not in _bld_src
      and "MIN(\"{dcol}\") FROM" in _bld_src,
      "min_max=%s 旧写法=%s" % ("_min_max(" in _bld_src,
                                'SELECT MIN("{dcol}"), MAX' in _bld_src))

check("C6 重表行数缓存链路齐（CLI --refresh-counts / 缓存文件 / cached 分支 / counts_in_total）",
      all(x in _bld_src for x in ("--refresh-counts", "COUNT_CACHE", "_cached_count(",
                                  "count_rows: cached", "counts_in_total")),
      "缺=%s" % [x for x in ("--refresh-counts", "COUNT_CACHE", "_cached_count(",
                             "count_rows: cached", "counts_in_total") if x not in _bld_src])

# 用真实构建器的注释生成函数做单元验证（不需要连库）：
sys.path.insert(0, str(BASE))
from data import build_lake_matrix as _B  # noqa: E402

_row = {
    "key": "minute_1m", "cn": "1 分钟线", "rows": 496554965, "row_count_state": "partial",
    "heat_mode": "cadence", "counts_in_total": True,
    "carriers_detail": [
        {"kind": "sqlite", "label": "minute.db::minute_1m（供应商近端窄面板 · 整库体积）",
         "path": "cache/minute.db", "files": 1, "bytes": 51223437312, "rows": 237225973,
         "rows_source": "COUNT(*) 缓存（2026-11-28 22:20 实测，224.8s）", "row_state": "ok",
         "first": "2020-01-02", "last": "2026-11-27", "error": None},
        {"kind": "zip_dir", "label": "data/minute/download/1m_price_zip（供应商年度 zip）",
         "path": "data/minute/download/1m_price_zip", "files": 7, "bytes": 1230908901,
         "rows": None, "rows_source": "zip 内成员未计数（读 .parquet 页脚需先全量解压，成本过高）",
         "row_state": "skip", "first": "2020-01-02", "last": "2026-09-14", "error": None},
    ],
}
_note = _B._carrier_note(_row, {"minute.db": ["minute_1m", "minute_5m"]})
check("C7 载体注记不重复印同一载体 / 不写死旧体积 / 带缓存与共用整库提示",
      _note.count("minute.db::minute_1m") == 1
      and "26 GB" not in _note
      and "整库，与 minute_5m 共用" in _note
      and "缓存值" in _note and "≈" in _note,
      _note[:260])

check("C8 字节格式化按 GB/MB 自适应（51,223.4 MB 的写法消失）",
      _B._fmt_bytes(51223437312) == "51.22 GB"
      and _B._fmt_bytes(1230908901) == "1.23 GB"
      and _B._fmt_bytes(3097588501) == "3.10 GB",
      [_B._fmt_bytes(51223437312), _B._fmt_bytes(1230908901), _B._fmt_bytes(3097588501)])

check("C9 汇总视图行的行数不计入 stats.rows_total（避免与成员行重复）",
      'r.get("counts_in_total", True) is not False' in _bld_src
      and '"rows_excluded"' in _bld_src,
      "排除=%s rows_excluded=%s" % ('r.get("counts_in_total", True) is not False' in _bld_src,
                                    '"rows_excluded"' in _bld_src))

# ★R708：数据湖表头「行 / 体积 / 操作」传的是完整 `<th …>`（要右对齐），而 R.table 旧实现
#   又在外面包一层 <th> ⇒ 浏览器把嵌套 th 拆开，页面上多出 3 个空列头。
#   这条同时守住「render.js 支持完整 th」与「data.html 仍传完整 th」两端。
_rend = io.open(BASE / "ui_v2" / "core" / "render.js", encoding="utf-8-sig", errors="ignore").read()
check("C10 表格列头不重复包 <th>（数据湖表头曾多出 3 个空列）",
      "<th[\\s>]" in _rend and "<th style=\"text-align:right\">行</th>" in _ui_src,
      "render=%s data=%s" % ("<th[\\s>]" in _rend,
                             "<th style=\"text-align:right\">行</th>" in _ui_src))

print()
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
if FAILS:
    for f in FAILS:
        print("   XX " + f)
sys.exit(1 if FAILS else 0)
