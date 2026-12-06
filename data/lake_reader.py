"""data/lake_reader.py —— Parquet Lake 唯一读取接口

背景：2026-09-17 迁移作业把外部宽表（因子/特征/衍生指标）落到 `data/lake/`（27.3 GB），
      但当时**没有任何消费方**引用该目录 —— 数据"存下来了却用不上"。
      本模块补齐读取通道，角色与 `data/cache.py` 对 SQLite 的角色一致：
      **所有 lake 读取都走这里**，消费方不再自己拼路径。

设计原则（对齐 AGENTS.md）：
  · 动态：数据集清单**扫描目录得出**，不写死在代码里；新增目录自动可见。
  · 零副作用：只读，不写、不改、不迁移。
  · 显式缺口：缺数据集/缺日期返回空并给出可用范围，不静默返 None。

目录约定（由 m05_lake.py 生成）：
  data/lake/factors/l1/YYYY.parquet            因子 l1（按年合并，列 code/date/…）
  data/lake/factors/l2/YYYY.parquet            因子 l2
  data/lake/features/daily/{code}.parquet      日频特征（逐票）
  data/lake/features/daily_prepared/{code}.parquet
  data/lake/derived/technical_indicators/{code}.parquet
  data/lake/derived/valuation/YYYY.parquet     估值（按年合并）
  data/lake/derived/market_sentiment/{code}.parquet

统一列名：`code`（如 600519.SH）、`date`（YYYY-MM-DD 字符串）。日期列为**字符串**而非
        timestamp —— 迁移时统一如此（消除源侧 ns/us 精度混用），比较时请用同格式字符串。

用法：
    from data.lake_reader import Lake
    lk = Lake()
    lk.datasets()                                  # 列出可用数据集
    lk.info("factors/l1")                          # 行数/日期范围/列
    df = lk.read("factors/l1", dates=["2026-07-31"])          # 单日横截面
    df = lk.read("features/daily", codes=["600519.SH"], start="2026-01-01")
"""
from __future__ import annotations

from pathlib import Path
from typing import Iterable

import pandas as pd

LAKE_DIR = Path(__file__).resolve().parent / "lake"


class LakeError(RuntimeError):
    pass


class Lake:
    """Parquet lake 只读访问器。"""

    def __init__(self, root: Path | str | None = None):
        self.root = Path(root) if root else LAKE_DIR

    # ---------------------------------------------------------------- 清单
    def datasets(self) -> list[str]:
        """可用数据集名（相对 root 的 POSIX 路径），**扫描目录得出**。"""
        if not self.root.exists():
            return []
        out = []
        for d in sorted(self.root.rglob("*")):
            if d.is_dir() and any(d.glob("*.parquet")) and not any(x.is_dir() for x in d.iterdir()):
                out.append(d.relative_to(self.root).as_posix())
        return out

    def _dir(self, name: str) -> Path:
        d = self.root / name
        if not d.exists():
            raise LakeError(f"数据集不存在: {name}；可用: {self.datasets()}")
        return d

    def layout(self, name: str) -> str:
        """'year'（按年合并，如 factors/l1）或 'sym'（逐票，如 features/daily）。"""
        d = self._dir(name)
        files = list(d.glob("*.parquet"))
        if files and all(f.stem.isdigit() and len(f.stem) == 4 for f in files):
            return "year"
        return "sym"

    # ---------------------------------------------------------------- 元信息
    def info(self, name: str, sample: int = 2) -> dict:
        import pyarrow.parquet as pq
        d = self._dir(name)
        files = sorted(d.glob("*.parquet"))
        rows = sum(pq.ParquetFile(f).metadata.num_rows for f in files)
        cols = list(pq.ParquetFile(files[0]).schema_arrow.names) if files else []
        return {"name": name, "layout": self.layout(name), "files": len(files),
                "rows": rows, "columns": cols,
                "sample_files": [f.name for f in files[:sample]]}

    def date_range(self, name: str) -> tuple[str | None, str | None]:
        """(min_date, max_date)，统一返回 'YYYY-MM-DD' 字符串。

        注意：lake 内两种布局的 date 列 dtype 不同 ——
          年布局(factors/*, derived/valuation)迁移时已转为**字符串**；
          逐票布局(features/*, derived/technical_indicators|market_sentiment)保留源 **datetime64**。
        本方法统一成字符串，避免消费方拿到两种类型。
        """
        d = self._dir(name)
        files = sorted(d.glob("*.parquet"))
        if not files:
            return (None, None)

        def _norm(x):
            if x is None or (isinstance(x, float) and pd.isna(x)):
                return None
            return str(x)[:10]

        if self.layout(name) == "year":
            lo = pd.read_parquet(files[0], columns=["date"])["date"]
            hi = pd.read_parquet(files[-1], columns=["date"])["date"]
            return (_norm(lo.min()), _norm(hi.max()))
        lo, hi = None, None
        for f in files[:50]:
            s = pd.read_parquet(f, columns=["date"])["date"]
            if len(s):
                a, b = _norm(s.min()), _norm(s.max())
                lo = a if lo is None else min(lo, a)
                hi = b if hi is None else max(hi, b)
        return (lo, hi)

    # ---------------------------------------------------------------- 读取
    def read(self, name: str, codes: Iterable[str] | None = None,
             dates: Iterable[str] | None = None,
             start: str | None = None, end: str | None = None,
             columns: list[str] | None = None,
             year: int | str | None = None) -> pd.DataFrame:
        """读取数据集子集。

        codes   股票代码白名单（如 ['600519.SH']）
        dates   精确日期白名单（'YYYY-MM-DD'）
        start/end  日期闭区间（'YYYY-MM-DD'）
        year    仅年布局：只读该年文件（避免全量扫描）
        """
        d = self._dir(name)
        layout = self.layout(name)
        if layout == "year":
            files = sorted(d.glob("*.parquet"))
            if year is not None:
                files = [f for f in files if f.stem == str(year)]
                if not files:
                    raise LakeError(f"{name} 无 {year} 年文件")
        else:
            files = sorted(d.glob("*.parquet"))
            if codes:
                want = {c if c.endswith((".SH", ".SZ", ".BJ")) else f"{c}.{_guess_ex(c)}" for c in codes}
                files = [f for f in files if f.stem in want]
                if not files:
                    raise LakeError(f"{name} 未命中任何 code: {sorted(want)[:5]}")

        parts = []
        for f in files:
            try:
                df = pd.read_parquet(f, columns=columns)
            except Exception:
                df = pd.read_parquet(f)
                if columns:
                    df = df[[c for c in columns if c in df.columns]]
            parts.append(df)
        if not parts:
            return pd.DataFrame()
        out = pd.concat(parts, ignore_index=True)

        if "code" in out.columns and codes and layout == "year":
            want = {c if c.endswith((".SH", ".SZ", ".BJ")) else f"{c}.{_guess_ex(c)}" for c in codes}
            out = out[out["code"].isin(want)]
        if "date" in out.columns:
            s = out["date"].astype(str).str.slice(0, 10)
            out = out.assign(date=s)
            if dates:
                out = out[out["date"].isin(set(dates))]
            if start:
                out = out[out["date"] >= start]
            if end:
                out = out[out["date"] <= end]
        return out.reset_index(drop=True)

    def cross_section(self, name: str, date: str) -> pd.DataFrame:
        """单日横截面（因子/特征分析最常用）。"""
        if self.layout(name) == "year":
            return self.read(name, dates=[date], year=date[:4])
        # 逐票布局：全量扫太贵 → 明确提示用 read(codes=...) 或 factor 布局
        raise LakeError(
            f"{name} 为逐票布局，无单日索引；请用 read(codes=[...]) 或改用 factors/* 年布局。"
        )

    def latest_date(self, name: str) -> str | None:
        return self.date_range(name)[1]


def _guess_ex(code: str) -> str:
    """纯 6 位代码 → 交易所后缀（与 DSHQuant 口径一致）。"""
    c = str(code).zfill(6)
    if c.startswith(("60", "68", "90", "50", "51", "58", "11")):
        return "SH"
    if c.startswith(("92", "83", "87", "43")):
        return "BJ"
    return "SZ"


if __name__ == "__main__":
    lk = Lake()
    ds = lk.datasets()
    print(f"Parquet Lake: {lk.root}")
    print(f"数据集 {len(ds)} 个:")
    for n in ds:
        i = lk.info(n)
        print(f"  {n:34s} {i['layout']:4s} {i['files']:>5} 文件 {i['rows']:>12,} 行  {len(i['columns'])} 列")
