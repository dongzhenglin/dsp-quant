# -*- coding: utf-8 -*-
"""data/axdata_source.py — AxData（第十三批）取数层：定位并只读「数据源软件」落下的 store parquet
★2026-10-04 新增。

分工（本仓铁律）：**取数在「数据源软件」**（`datasource/adapters/axdata_lib.py`），
DSHQuant 只做**只读消费 + 落 SQLite**。本模块 = 消费侧唯一入口，角色与
`data/cnequity_source.py` / `data/capitalfarmer_source.py` / `data/eastmoney_reports_source.py` 一致。

设计原则
--------
· **显式缺口**：文件不存在 → 抛 `AxDataSourceError` 并给出"该跑哪条命令"，
  **绝不返回空表冒充"没数据"**（本仓反复强调的静默失效）。
· **零副作用**：只读，不写、不改 store。
· **列清单来自 parquet 本身**：上层写入器要按"声明列 ⊆ 实际列"做校验
  （见 `data/fetch_axdata.py::_assert_columns`）—— 这是对 AxData 审计结论的直接采纳：
  它的 `storage.write_core_table` 会**静默丢弃非 schema 列**，本仓**不允许**这种静默裁列。

store 路径约定（由 `datasource/adapters/axdata_lib.py` 写入）
-------------------------------------------------------------
  store/corp_governance/axdata_pledge.parquet             股权质押（按统计日）
  store/corp_governance/axdata_guarantee.parquet          对外担保（按公告区间）
  store/corp_governance/axdata_lawsuit.parquet            公司诉讼（按公告区间）
  store/corp_governance/axdata_mgmt_hold_change.parquet   高管持股变动明细（增持/减持）
  store/analyst_rating/axdata_rating.parquet              机构投资评级（按日）
  store/industry_pe/axdata_industry_pe.parquet            行业静态市盈率（两套分类）
  store/listing_lifecycle/axdata_listing.parquet          时点化股票池（交易所官方）

用法
----
    from data.axdata_source import AxData, TABLES
    src = AxData()
    src.info("pledge")                      # 行数/列/日期范围（只读元数据）
    df = src.read("pledge")                 # 全量
    df = src.read("listing", start="2026-01-01", end="2026-03-31")
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pandas as pd

BASE = Path(__file__).resolve().parent.parent                     # <仓根>/DSHQuant
# ★R45：默认值改为**同级目录**（"数据源软件"与 DSHQuant 同级），不再写死搬家前的旧根
SOURCE_ROOT = Path(os.environ.get("DSQ_SOURCE_ROOT") or (BASE.parent / "数据源软件"))
STORE = SOURCE_ROOT / "store"

# 逻辑名 → (store 相对路径, 口径说明)
TABLES: dict[str, dict[str, Any]] = {
    "pledge": {"path": "corp_governance/axdata_pledge.parquet",
               "note": "股权质押（巨潮），按统计日 stat_date；pledged_shares 单位=万股（已用 pledge_event 原文反算确认）"},
    "guarantee": {"path": "corp_governance/axdata_guarantee.parquet",
                  "note": "对外担保（巨潮），按公告区间 announcement_period；金额单位=万元（比值已自洽验证）"},
    "lawsuit": {"path": "corp_governance/axdata_lawsuit.parquet",
                "note": "公司诉讼（巨潮），按公告区间；金额单位=万元"},
    "mgmt_hold_change": {"path": "corp_governance/axdata_mgmt_hold_change.parquet",
                         "note": "高管持股变动明细（巨潮），change_type=增持/减持；beginning/ending 单位=万股、change_shares 单位=股"},
    "rating": {"path": "analyst_rating/axdata_rating.parquet",
               "note": "机构投资评级（巨潮），按发布日 publish_date"},
    "industry_pe": {"path": "industry_pe/axdata_industry_pe.parquet",
                    "note": "行业静态市盈率（巨潮），按 change_date × classification × industry_code"},
    "listing": {"path": "listing_lifecycle/axdata_listing.parquet",
                "note": "时点化股票池（交易所官方），按 trade_date；list_date/delist_date/listing_status"},
}

# ★R45：原写死旧根 D:\DEEPSEEK\数据源软件 —— 改为按当前仓推导（SOURCE_ROOT 由本文件定位）
_FETCH_HINT = ("先在「数据源软件」取数（写 store parquet），再跑本写入器："
               "  cd " + str(SOURCE_ROOT) + " && "
               "<venv>\\Scripts\\python.exe -X utf8 -m datasource fetch {domain} "
               "--date YYYY-MM-DD --date-end YYYY-MM-DD")


class AxDataSourceError(RuntimeError):
    pass


class AxData:
    """AxData 落地的 store parquet 只读访问器。"""

    def __init__(self, store: Path | str | None = None) -> None:
        self.store = Path(store) if store else STORE

    # ---------------------------------------------------------------- 定位
    def path(self, name: str) -> Path:
        spec = TABLES.get(name)
        if spec is None:
            raise AxDataSourceError(f"未知数据集 {name!r}；可用：{sorted(TABLES)}")
        p = self.store / spec["path"]
        if not p.exists():
            dom = spec["path"].split("/")[0]
            raise AxDataSourceError(
                f"store 文件不存在：{p}\n"
                f"  ⇒ 该域还没取过数（或取数失败）。{_FETCH_HINT.format(domain=dom)}")
        return p

    def exists(self, name: str) -> bool:
        spec = TABLES.get(name)
        return bool(spec) and (self.store / spec["path"]).exists()

    # ---------------------------------------------------------------- 读取
    def read(self, name: str, start: str | None = None, end: str | None = None,
             columns: list[str] | None = None) -> pd.DataFrame:
        """读一个数据集。start/end 按 **YYYY-MM-DD** 过滤（自动挑可用的日期列）。

        ★日期列**按优先级试探**而不是写死一个：不同数据集的主日期列不同
        （stat_date / announcement_date / publish_date / change_date / trade_date），
        写死一个会在换源后静默过滤成 0 行。
        """
        p = self.path(name)
        df = pd.read_parquet(p, columns=columns) if columns else pd.read_parquet(p)
        if start or end:
            col = _pick_date_col(df)
            if col is None:
                raise AxDataSourceError(
                    f"{name} 没有任何已知日期列（{sorted(df.columns)}），无法按区间过滤；"
                    f"请不传 start/end 或改用其它数据集")
            s = df[col].astype(str).str.slice(0, 10).str.replace("-", "", regex=False)
            df = df.assign(**{f"__d": s})
            if start:
                df = df[df["__d"] >= str(start).replace("-", "")]
            if end:
                df = df[df["__d"] <= str(end).replace("-", "")]
            df = df.drop(columns=["__d"]).reset_index(drop=True)
        return df

    def info(self, name: str) -> dict[str, Any]:
        """行数 / 列 / 各日期列范围（只读元数据，不载入全表——大表也不怕）。"""
        import pyarrow.parquet as pq
        p = self.path(name)
        pf = pq.ParquetFile(p)
        cols = list(pf.schema_arrow.names)
        out: dict[str, Any] = {"name": name, "file": str(p), "rows": int(pf.metadata.num_rows),
                               "columns": cols, "note": TABLES[name]["note"]}
        date_cols = [c for c in cols if _looks_date(c)]
        if date_cols:
            df = pd.read_parquet(p, columns=date_cols)
            rng = {}
            for c in date_cols:
                s = df[c].astype(str).str.slice(0, 10)
                s = s[s.str.len() == 10]
                if len(s):
                    rng[c] = [s.min(), s.max()]
            out["date_ranges"] = rng
        return out


def _looks_date(col: str) -> bool:
    c = col.lower()
    return c.endswith(("_date", "date")) or c in ("trade_date", "stat_date")


_DATE_PRIORITY = ("trade_date", "stat_date", "announcement_date", "publish_date",
                  "change_date", "end_date", "change_date_raw")


def _pick_date_col(df: pd.DataFrame) -> str | None:
    for c in _DATE_PRIORITY:
        if c in df.columns:
            return c
    return None


if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    src = AxData()
    print(f"store: {src.store}")
    for nm in TABLES:
        try:
            i = src.info(nm)
            rng = " ".join(f"{k}:{v[0]}~{v[1]}" for k, v in (i.get("date_ranges") or {}).items())
            print(f"  {nm:18s} {i['rows']:>9,} 行 {len(i['columns']):>2} 列  {rng}")
        except AxDataSourceError as e:
            print(f"  {nm:18s} ✗ {str(e).splitlines()[0]}")
