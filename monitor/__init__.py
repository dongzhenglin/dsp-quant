# -*- coding: utf-8 -*-
"""monitor — 盘中监控与预警（移植自 go-stock 的推送/操作计划/异动监控能力）
★2026-10-03 新增。

为什么单独一层（而不是塞进 risk/ 或 execution/）：
  risk/      = 规则与判定（写死引擎，盘后/盯市）
  execution/ = 下单与执行可靠性与状态机（纸面/实盘桥）
  本层        = **盘中的"看到→提醒"**：实时快照轮询、情景触发、多通道推送、异动抓取
  三者的数据来源与运行节奏不同（盘后 vs 盘中轮询 vs 事件流），混在一起会互相拖慢。

模块清单：
  notify.py       多通道推送（钉钉/飞书/企业微信/自定义 webhook/控制台）—— 配置驱动
  store.py        monitor.db 存储（操作计划 / 计划触发记录 / 异动事件 / 推送账本）
  plan.py         每日操作计划（多情景预案）CRUD
  plan_monitor.py 盘中情景触发监控（触发区间 / 止损 / 目标）→ 推送（去重）
  changes.py      全市场异动抓取（东财 push2ex）→ 过滤关注集 → 推送
"""
__all__ = ["notify", "store", "plan", "plan_monitor", "changes", "code_variants", "code6"]


def code6(code) -> str:
    """任意写法 → 6 位裸代码。'600519.SH'/'sh600519'/'600519' → '600519'；非法 → ''。"""
    import re
    s = str(code or "").strip().upper()
    m = re.search(r"(\d{6})", s)
    return m.group(1) if m else ""


def code_variants(code) -> list:
    """一个标的在**本仓不同库里真实并存的写法**（★踩坑：写法不统一，用错就是静默 0 行）。

    实测（2026-10-03）：
      · `data/cache/bars.db::daily_bar.code`   = `'000001.SZ'`（带后缀）
      · `data/cache/monitor.db::operation_plan`= 6 位裸码（本模块写入时归一）
      · `rzrq_stock.db::margin_stock`          = 两种并存（AGENTS.md 数据边界已记）
    ⇒ 任何跨库按代码 join/过滤，先扩成 variants 再 `IN (...)`，不要凭印象写死一种。

    ★★2026-10-04 修两个实测缺陷（数据库框架审计 + Lead 复现）：
      ① **北交所 920 号段被判成上交所**：旧写法
         `ex = "SH" if c[0] in ("5","6","9") else ("BJ" if c.startswith(("4","8","92")) else "SZ")`
         —— 三元表达式是**先判 SH 再判 BJ**，而 `'9' in ("5","6","9")` 先命中 ⇒ `920001`
         返回 `'920001.SH'`。实测 `code_variants('920001')` = `['920001','920001.SH','sh920001']`（错），
         而 `cache.py::_infer_ts_code('920001')` = `'920001.BJ'`（对）；且 `margin_stock` 里**确实有 920992**。
         ⇒ 按旧写法去 `IN (...)` 查北交所永远命中不到真行（静默 0 行）。
         现在北交所判据（`4`/`8`/`92` 开头）**排在最前**，与 `cache.py` 口径一致。
      ② **缺 `SH.000001` / `.XSHE` 这类前缀式写法**（实测 `bars.db::daily_bar.code` 同列并存
         `000001.SZ` 后缀式 与 `SH.000001`/`SZ.399673` 前缀式，共 69,304 行指数伪行）
         ⇒ 只给后缀+小写前缀，跨库 join bars 的指数字段时仍会静默 0 行。现在把
         `SH.600519` 这种**大写点前缀**与 `.XSHE`/`.XSHG` 也一并给出（只多不少，不会误伤）。
    ★返回顺序＝"最可能的写法优先"，调用方用于 `IN (...)` 时顺序无关，但用于"首选写法"时有意义。
    """
    c = code6(code)
    if not c:
        return []
    # ★判定顺序：北交所（4/8/92）→ 上交所（5/6/9）→ 深交所。顺序错了就是上面那个 920001 缺陷。
    if c.startswith(("4", "8", "92")):
        ex = "BJ"
    elif c[0] in ("5", "6", "9"):
        ex = "SH"
    else:
        ex = "SZ"
    xs = {"SH": ".XSHG", "SZ": ".XSHE", "BJ": ".BJSE"}.get(ex, "")
    out = [c, f"{c}.{ex}", f"{ex.lower()}{c}", f"{ex}.{c}"]
    if xs:
        out.append(f"{c}{xs}")
    return out


