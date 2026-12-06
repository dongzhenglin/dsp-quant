# -*- coding: utf-8 -*-
"""data/tushare_status.py — 把 Tushare 日线增量的结果**如实**分三态（★2026-11-18）。

为什么单独抽出来
----------------
`incremental_daily_tushare.py` 在**没配 token** 时是「设计内跳过」：
    [tushare] 未配置 Tushare token（config/params.yaml → data.tushare_token，或环境变量 TUSHARE_TOKEN）
              ：缺省表示未接入该源 → 跳过        ← rc=0
但调用方（`data/daily_pipeline.py` / `data/manual_update_worker.py`）原来只看 `rc==0 and "已入库"`，
未命中就一律打「⚠ Tushare 日线增量失败 → 回退…」——把「没接入该源」写成「失败」，
业主看到日志以为是故障（2026-11-18 报障）。

三态：
  · ok              —— 真入库（rc=0 且输出含「已入库」）
  · not-configured  —— 缺 token，设计内跳过（**不是失败**；走腾讯批量兜底即可）
  · failed          —— 其它（rc≠0 / 超时 / 输出异常）→ 这才值得告警
"""
from __future__ import annotations

NOT_CONFIGURED_MARKERS = ("未配置 Tushare token", "未接入该源", "缺省表示未接入")
OK_MARKERS = ("已入库",)


def classify(stdout: str, rc: int) -> str:
    out = stdout or ""
    if rc == 0 and any(m in out for m in OK_MARKERS):
        return "ok"
    if any(m in out for m in NOT_CONFIGURED_MARKERS):
        return "not-configured"
    return "failed"


def label(state: str) -> str:
    return {"ok": "Tushare 已入库",
            "not-configured": "Tushare 未接入（未配置 token，设计内跳过）",
            "failed": "Tushare 失败"}.get(state, state)
