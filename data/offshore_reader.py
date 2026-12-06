# -*- coding: utf-8 -*-
"""data/offshore_reader.py — 港/美分时数据读取器（DSHQuant ↔ 数据源软件 store）。

背景（2026-10-03）
------------------
起因是用户提问：能否借 GitHub `nzai/stockrecorder`（Go 版"每交易日记录港/美/A股全市场
1 分钟分时"的守护进程）补全 DSHQuant 的数据 / 优化下载功能。

结论（实测，详见 `docs/数据源补全_港美分时与Yahoo条件源_20261003.md`）：
  · stockrecorder **唯一数据源 Yahoo Finance** 在大陆返回 403
    （「no longer be accessible from mainland China」公告页）→ 整包不可直接用；
  · 但它想做的**那件事**（港/美分时）本工作区有可达等价通道 → 已落地为
    「数据源软件」的两个新域 `hk_minute` / `us_minute`（腾讯公开接口）。
  · DSHQuant 侧此前**零海外数据**（AGENTS.md 数据边界段），故补一个**只读通道**，
    让因子/研究能直接消费，而不必知道 store 的目录布局。

本模块**只读**，不取数、不写库、不改任何生产资产（取数一律在数据源软件侧）。
缺文件时**如实报错**，绝不返回空 DataFrame 冒充"没有数据"。

数据布局（数据源软件根目录下）
------------------------------
  store/hk_minute/hk_tencent_minute.parquet      港股当日 1 分钟分时
  store/us_minute/us_tencent_minute.parquet      美股当日 1 分钟分时
  store/us_minute/us_tencent_after_hours.parquet 美股盘后快照（每只一行）

列（严格白名单，详见 offshore_quote 模块 docstring）
---------------------------------------------------
  分时表：date, code, market, time, datetime, price,
          volume(增量), amount(增量), cum_volume(累计), cum_amount(累计), source
  盘后表：date, code, after_last, after_volume, after_pct, after_netchange,
          after_time, after_tag, season, source

★口径三条（务必知悉，否则会算错）
  1. `volume`/`amount` 是**由累计值算出的增量**（首行无前值 → 空）；
     想要"该分钟真实成交"用增量列，**不要**直接用 cum_* 做 IC（那是单调递增的假信号）。
  2. 美股通道**不提供成交额** → `cum_amount`/`amount` 恒空（不是缺失，是上游没有）。
     港股是 4 段（有额），美股是 3 段（无量）——用 `market` 列区分。
  3. 上游**只给当日** → 历史靠每日累积；漏跑一天即永久缺口。

用法
----
    from data.offshore_reader import load_minute, load_after_hours, status
    df = load_minute("hk_minute", code="hk00700")
    print(status())

命令行：
    python data/offshore_reader.py --status
    python data/offshore_reader.py --minute hk_minute --code hk00700 --tail 5
    python data/offshore_reader.py --after-hours
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

BASE = Path(__file__).resolve().parent.parent          # D:\DEEPSEEK\DSHQuant
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

DOMAINS = ("hk_minute", "us_minute")
STORE_FILES = {
    "hk_minute": {"minute": "hk_tencent_minute.parquet"},
    "us_minute": {"minute": "us_tencent_minute.parquet",
                  "after_hours": "us_tencent_after_hours.parquet"},
}

MINUTE_COLS = ("date", "code", "market", "time", "datetime", "price",
               "volume", "amount", "cum_volume", "cum_amount", "source")
AFTER_HOURS_COLS = ("date", "code", "after_last", "after_volume", "after_pct",
                    "after_netchange", "after_time", "after_tag", "season", "source")


class OffshoreUnavailable(RuntimeError):
    """数据源软件缺失，或该域还没跑过 → 明确报错（不返回空表冒充「没数据」）。"""


def datasource_root() -> Path:
    """定位「数据源软件」根目录。复用 DSHQuant 既有桥接层的候选逻辑。"""
    try:
        from data import datasource_bridge as _br            # noqa: WPS433
        r = _br.root()
        if r is not None:
            return Path(r)
    except Exception:                                        # noqa: BLE001
        pass
    cand = BASE.parent / "数据源软件"
    if (cand / "datasource" / "core" / "base.py").exists():
        return cand
    # ★R45：原写死旧根路径 ⇒ 改为**按当前仓推导**（BASE 由本文件定位）
    raise OffshoreUnavailable(
        f"未找到「数据源软件」：预期 {(BASE.parent / '数据源软件' / 'datasource' / 'core' / 'base.py')}；"
        "可用环境变量 DS_DATASOURCE_ROOT 指定")


def _store_file(domain: str, kind: str = "minute") -> Path:
    if domain not in DOMAINS:
        raise ValueError(f"未知域 {domain!r}；支持 {list(DOMAINS)}")
    root = datasource_root()
    return root / "store" / domain / STORE_FILES[domain][kind]


def _read_parquet(p: Path) -> List[Dict[str, Any]]:
    import pandas as pd                                      # noqa: WPS433
    return pd.read_parquet(p).to_dict("records")


def _require(p: Path, hint: str) -> Path:
    if not p.exists():
        raise OffshoreUnavailable(
            f"该域还没有落盘文件：{p}\n"
            f"  → 先跑一次数据源软件（港/美分时上游**只给当日**，需每日跑才能攒历史）：\n"
            f"     {(BASE.parent / '数据源软件' / '数据源软件.cmd')} update --only {p.parent.name}\n"   # ★R45
            f"  {hint}")
    return p


def load_minute(domain: str, code: Optional[str] = None,
                date: Optional[str] = None) -> List[Dict[str, Any]]:
    """读港/美分时（list[dict]，列见模块 docstring）。缺文件 → OffshoreUnavailable。"""
    p = _require(_store_file(domain, "minute"), "")
    rows = _read_parquet(p)
    if code:
        rows = [r for r in rows if str(r.get("code")) == str(code)]
    if date:
        rows = [r for r in rows if str(r.get("date")) == str(date)]
    return rows


def load_after_hours(code: Optional[str] = None) -> List[Dict[str, Any]]:
    """读美股**盘后快照**（每只一行）。这是本工作区唯一的境外盘后数据。"""
    p = _require(_store_file("us_minute", "after_hours"),
                 "（盘后快照随 us_minute 域一起产出）")
    rows = _read_parquet(p)
    if code:
        rows = [r for r in rows if str(r.get("code")) == str(code)]
    return rows


def status() -> Dict[str, Any]:
    """只读体检：文件是否存在、行数、覆盖标的与交易日、以及**落盘时的自校验结论**。

    `selfcheck` 来自适配器把末行累计量与腾讯快照逐位比对的结果（volume_match）；
    它是这份数据"口径可信"的证据，不是装饰。
    """
    out: Dict[str, Any] = {"available": False, "root": "", "domains": {}}
    try:
        root = datasource_root()
    except OffshoreUnavailable as e:
        out["reason"] = str(e)
        return out
    out["available"] = True
    out["root"] = str(root)
    for dom in DOMAINS:
        info: Dict[str, Any] = {}
        for kind, fname in STORE_FILES[dom].items():
            p = root / "store" / dom / fname
            entry: Dict[str, Any] = {"path": str(p), "exists": p.exists()}
            if p.exists():
                try:
                    rows = _read_parquet(p)
                    entry["rows"] = len(rows)
                    entry["codes"] = sorted({str(r.get("code")) for r in rows})
                    entry["dates"] = sorted({str(r.get("date")) for r in rows})
                    entry["columns"] = list(rows[0].keys()) if rows else []
                    entry["mtime"] = p.stat().st_mtime
                except Exception as e:                   # noqa: BLE001
                    entry["error"] = f"{type(e).__name__}: {str(e)[:140]}"
            info[kind] = entry
        # 台账里的自校验结论（_manifest.json 的 latest 条目 meta）
        try:
            man = json.loads((root / "store" / "_manifest.json").read_text(encoding="utf-8"))
            hist = [h for h in (man.get(dom) or []) if h.get("name") in
                    {Path(v).stem for v in STORE_FILES[dom].values()}]
            if hist:
                info["manifest_latest"] = {k: hist[-1].get(k) for k in
                                           ("name", "written_at", "rows", "prev_rows", "shrunk")}
                meta = (hist[-1].get("meta") or {})
                if meta.get("selfcheck"):
                    info["selfcheck"] = meta["selfcheck"]
        except Exception:                                # noqa: BLE001
            pass
        out["domains"][dom] = info
    return out


def _fmt(v: Any) -> str:
    return json.dumps(v, ensure_ascii=False, indent=1)


def main() -> int:
    ap = argparse.ArgumentParser(description="港/美分时读取器（只读）")
    ap.add_argument("--status", action="store_true", help="只读体检")
    ap.add_argument("--minute", choices=list(DOMAINS), help="读某个域的分时")
    ap.add_argument("--code", help="过滤标的，如 hk00700 / usAAPL")
    ap.add_argument("--date", help="过滤交易日 YYYY-MM-DD")
    ap.add_argument("--after-hours", action="store_true", help="读美股盘后快照")
    ap.add_argument("--tail", type=int, default=0, help="只打印最后 N 行")
    a = ap.parse_args()

    if a.status or not (a.minute or a.after_hours):
        print(_fmt(status()))
        return 0
    try:
        rows = load_after_hours(a.code) if a.after_hours else load_minute(a.minute, a.code, a.date)
    except OffshoreUnavailable as e:
        print(f"[不可用] {e}")
        return 2
    print(f"行数 {len(rows)}")
    for r in (rows[-a.tail:] if a.tail else rows[:3]):
        print(" ", _fmt(r).replace("\n", " "))
    return 0


if __name__ == "__main__":
    sys.exit(main())
