# -*- coding: utf-8 -*-
r"""data/import_contract.py — 导入结果契约 + 幂等比对（「重导一遍 = 0 写入」）

═══ 为什么有这一层（2026-11-21，借鉴 khQuant `stock_db.py:568 _incoming_rows_unchanged`）═══
`INSERT OR REPLACE` 会把「覆盖同值」也计成一次写 ⇒ 日志里的「写库完成 N 行」无法证明
"这次真的写进了新数据"。khQuant 的做法是写前做一次**反连接逐字段比对**：
    COUNT(*) FILTER (WHERE t.key IS NULL OR i.col IS DISTINCT FROM t.col)
命中即「已是最新」；DSH 此前没有任何通用实现（只有个别脚本的 `--verify` 体检）。
本模块提供两件东西：
1. **结果契约**：七类计数 + 失败代码清单（对齐 khQuant 的 success/up_to_date/no_data/
   failed/partial/skipped/adjustment_failed；我们另加 unsupported），统一机器可读行 + JSON。
2. **幂等比对**：`compare_frame`（SQLite 反连接）/ `compare_parquet`（同语义 pandas 版）。
   命中即 `identical`；有差异才计 `written`。

═══ 口径纪律 ═══
* 比对是**只读**的：不改目标表、不建持久表（临时表只在连接内）。
* 逐字段比较必须**排除自增/运行态列**（如 `updated_at`），否则永远"有差异"。
* 键为复合键（`code,date` / `code,trade_time`）时按复合键反连接；`exact_range=True`
  还要求「库内该窗口行数 == 来货行数」（缺行也算差异）。

用法：
    from data.import_contract import Result, compare_frame, compare_parquet
    res = Result(source="tencent", period="1d", window=(d, d))
    cmp = compare_frame(con, "daily_bar", df, keys=["code", "date"],
                        cols=["open", "high", "low", "close", "volume", "amount"],
                        extra="AND adjust='qfq'", time_col="date",
                        window=(start, end), exact_range=True)
    res.identical, res.written = cmp["identical"], cmp["diff"]
    log(res.line())          # 机器可读一行
"""
from __future__ import annotations

import json
import time
from datetime import datetime
from pathlib import Path

__all__ = ["CATEGORIES", "Result", "compare_frame", "compare_parquet", "selftest"]

#: 结果七类（+ unsupported）。与 khQuant 的 success/up_to_date/no_data/failed/
#: partial/skipped/adjustment_failed 对应关系见模块 docstring。
CATEGORIES = ("written", "identical", "empty", "failed", "unsupported", "skipped", "partial")

_KEY_SQL = {"code": "TEXT", "date": "TEXT", "trade_time": "TEXT", "month": "TEXT",
            "time": "TEXT", "symbol": "TEXT", "ann_date": "TEXT", "end_date": "TEXT"}


class Result:
    """一次导入的结果（七类计数 + 代码清单）。字段名即 JSON 键，勿随意改名。"""

    def __init__(self, source="", period="", window=("", ""), note=""):
        self.source = str(source)
        self.period = str(period)
        self.window = tuple(str(x) for x in window)
        self.written = 0
        self.identical = 0
        self.empty = 0
        self.failed = 0
        self.unsupported = 0
        self.skipped = 0
        self.partial = 0
        self.failed_codes = []
        self.empty_codes = []
        self.unsupported_codes = []
        self.note = str(note)
        self.ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    # ── 计数 ──────────────────────────────────────────────
    def add_failed(self, codes=(), n=None):
        codes = [str(c) for c in codes]
        self.failed_codes.extend(codes)
        self.failed += int(n if n is not None else len(codes))

    def add_empty(self, codes=(), n=None):
        codes = [str(c) for c in codes]
        self.empty_codes.extend(codes)
        self.empty += int(n if n is not None else len(codes))

    def add_unsupported(self, codes=(), n=None):
        codes = [str(c) for c in codes]
        self.unsupported_codes.extend(codes)
        self.unsupported += int(n if n is not None else len(codes))

    # ── 输出 ──────────────────────────────────────────────
    def as_dict(self) -> dict:
        d = {"source": self.source, "period": self.period,
             "window": list(self.window), "ts": self.ts, "note": self.note}
        for k in CATEGORIES:
            d[k] = int(getattr(self, k))
        for k in ("failed_codes", "empty_codes", "unsupported_codes"):
            v = getattr(self, k)
            d[k] = v[:50]                      # 只留前 50，全量在 JSON 文件里
            d[k + "_n"] = len(v)
        return d

    def line(self) -> str:
        """机器可读一行（日志/任务台账用；解析方只认 `key=value` 与 `key=[..]`）"""
        parts = ["[结果]", "source=%s" % (self.source or "-"),
                 "period=%s" % (self.period or "-")]
        for k in CATEGORIES:
            parts.append("%s=%d" % (k, int(getattr(self, k))))
        if self.failed_codes:
            parts.append("failed_codes=[%s]" % ",".join(self.failed_codes[:10]))
        if self.note:
            parts.append("note=%s" % self.note)
        return " ".join(parts)

    def save(self, directory, name=None) -> str:
        """落一份 JSON（默认 logs/import_<source>_<ts>.json），返回路径"""
        p = Path(directory)
        p.mkdir(parents=True, exist_ok=True)
        fn = name or "import_%s_%s.json" % (self.source or "x",
                                            time.strftime("%Y%m%d_%H%M%S"))
        fp = p / fn
        fp.write_text(json.dumps(self.as_dict(), ensure_ascii=False, indent=1),
                      encoding="utf-8")
        return str(fp)


# ──────────────────────────────────────────────────────────────
# 幂等比对（SQLite 反连接）
# ──────────────────────────────────────────────────────────────
def _sql_type(col: str, series) -> str:
    if col in _KEY_SQL:
        return _KEY_SQL[col]
    try:
        import pandas as pd
        if pd.api.types.is_numeric_dtype(series):
            return "REAL"
    except Exception:
        pass
    return "TEXT"


def compare_frame(con, table, df, keys, cols, extra="", time_col=None,
                  window=None, exact_range=True) -> dict:
    """反连接比对：来货 df vs 库内 ``table``（同一窗口）。

    参数
    ----
    con      : sqlite3 连接（只读/只写均可；只用临时表 + SELECT）
    table    : 目标表名
    df       : 来货 DataFrame（须含 keys + cols）
    keys     : 复合键列（如 ["code","date"]）
    cols     : 参与比较的业务列（**排除 updated_at 这类运行态列**）
    extra    : 附加 WHERE（如 "AND adjust='qfq'"）
    time_col : 用于窗口过滤的列（缺省取 keys 里第一个日期型列；None=不过滤）
    window   : (start, end) 字符串；None=用 df 的 min/max（time_col 存在时）
    exact_range : True ⇒ 库内窗口行数必须等于来货行数（少行=差异）

    返回 dict：``{incoming, stored, diff, identical, missing, exact}``
      · diff      = 来货中「库里没有」或「任一业务列不同」的行数
      · identical = incoming - diff
      · missing   = 库内有而**来货没有**的行数（只在 window 给定时可算，否则 0）
    """
    import pandas as pd

    keys = list(keys)
    cols = [c for c in list(cols) if c not in keys]
    if df is None or len(df) == 0:
        return {"incoming": 0, "stored": 0, "diff": 0, "identical": 0,
                "missing": 0, "exact": True}
    miss = [c for c in keys + cols if c not in df.columns]
    if miss:
        raise ValueError("compare_frame: df 缺列 %s" % miss)

    if window is None and time_col:
        w = df[time_col].astype(str)
        window = (w.min(), w.max())

    d = df[keys + cols].copy()
    decl = ", ".join('"%s" %s' % (c, _sql_type(c, d[c])) for c in keys + cols)
    con.execute("DROP TABLE IF EXISTS temp._ic_in")
    con.execute("CREATE TEMP TABLE _ic_in (%s)" % decl)
    try:
        con.executemany(
            "INSERT INTO _ic_in (%s) VALUES (%s)" % (
                ",".join('"%s"' % c for c in keys + cols),
                ",".join("?" * (len(keys) + len(cols)))),
            [tuple(None if pd.isna(v) else v for v in row)
             for row in d.itertuples(index=False, name=None)])
        join = " AND ".join('t."%s" = i."%s"' % (k, k) for k in keys)
        differences = " OR ".join('i."%s" IS NOT t."%s"' % (c, c) for c in cols) or "0"
        where = extra or ""
        args = []
        if time_col and window:
            where += ' AND t."%s" BETWEEN ? AND ?' % time_col
            args += [str(window[0]), str(window[1])]
        sql = (
            "WITH existing AS (SELECT * FROM \"%s\" t WHERE 1=1 %s) "
            "SELECT (SELECT COUNT(*) FROM existing), "
            "       SUM(CASE WHEN t.\"%s\" IS NULL OR (%s) THEN 1 ELSE 0 END), "
            "       SUM(CASE WHEN t.\"%s\" IS NOT NULL THEN 1 ELSE 0 END) "
            "FROM _ic_in i LEFT JOIN existing t ON %s"
            % (table, where, keys[0], differences, keys[0], join))
        stored, diff, matched = con.execute(sql, args).fetchone()
        stored = int(stored or 0)
        diff = int(diff or 0)
        matched = int(matched or 0)
        missing = max(0, stored - matched) if exact_range else 0
        return {"incoming": int(len(d)), "stored": stored, "diff": diff,
                "identical": int(len(d)) - diff, "missing": missing,
                "exact": (stored == len(d)) if exact_range else True}
    finally:
        con.execute("DROP TABLE IF EXISTS temp._ic_in")


def compare_parquet(path, df, keys, cols) -> dict:
    """同语义的 parquet 版（无库可比时用：重跑同一日应 written=0 / identical=N）"""
    import pandas as pd

    path = Path(path)
    if not path.exists():
        return {"incoming": int(len(df)), "stored": 0, "diff": int(len(df)),
                "identical": 0, "missing": 0, "exact": False, "exists": False}
    old = pd.read_parquet(path)
    keys, cols = list(keys), [c for c in list(cols) if c not in keys]
    for c in keys + cols:
        if c not in old.columns or c not in df.columns:
            return {"incoming": int(len(df)), "stored": int(len(old)),
                    "diff": int(len(df)), "identical": 0,
                    "missing": 0, "exact": False, "exists": True}
    a = old[keys + cols].copy()
    b = df[keys + cols].copy()
    # 统一 float 比较（parquet 可能把 int 存成 float）
    for c in cols:
        a[c] = pd.to_numeric(a[c], errors="coerce")
        b[c] = pd.to_numeric(b[c], errors="coerce")
    merged = b.merge(a, on=keys, how="left", suffixes=("", "_old"), indicator=True)
    left_only = merged["_merge"] == "left_only"
    diffmask = left_only.copy()
    for c in cols:
        both = ~left_only
        ne = ~((merged[c] == merged[c + "_old"]) |
               (merged[c].isna() & merged[c + "_old"].isna()))
        diffmask = diffmask | (both & ne)
    diff = int(diffmask.sum())
    stored = int(len(old))
    missing = max(0, stored - (len(b) - diff))
    return {"incoming": int(len(b)), "stored": stored, "diff": diff,
            "identical": int(len(b)) - diff, "missing": missing,
            "exact": stored == len(b), "exists": True}


# ──────────────────────────────────────────────────────────────
def selftest() -> list:
    import sqlite3

    import pandas as pd

    out = []

    def chk(name, ok, detail=""):
        out.append((name, bool(ok), detail))

    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE t (code TEXT, date TEXT, close REAL, updated_at TEXT)")
    df = pd.DataFrame({"code": ["A", "B"], "date": ["2026-01-02", "2026-01-02"],
                       "close": [10.0, 20.0]})
    con.executemany("INSERT INTO t VALUES (?,?,?,?)",
                    [("A", "2026-01-02", 10.0, "x"), ("B", "2026-01-02", 20.0, "x")])
    r1 = compare_frame(con, "t", df, ["code", "date"], ["close"],
                       time_col="date", window=("2026-01-02", "2026-01-02"))
    chk("① 重导同值 ⇒ diff=0 / identical=2", r1["diff"] == 0 and r1["identical"] == 2, r1)

    df2 = df.copy(); df2.loc[1, "close"] = 20.5
    r2 = compare_frame(con, "t", df2, ["code", "date"], ["close"],
                       time_col="date", window=("2026-01-02", "2026-01-02"))
    chk("② 改一个值 ⇒ diff=1 / identical=1", r2["diff"] == 1 and r2["identical"] == 1, r2)

    df3 = df[df["code"] == "A"]
    r3 = compare_frame(con, "t", df3, ["code", "date"], ["close"],
                       time_col="date", window=("2026-01-02", "2026-01-02"))
    chk("③ exact_range：库里多一行 ⇒ exact=False", r3["exact"] is False and r3["missing"] == 1, r3)

    # ④ NULL 与 0 必须算不同（SQLite 的 IS NOT 是 null-safe，这正是要用它的原因）
    con.execute("CREATE TABLE u (code TEXT, date TEXT, v REAL)")
    con.execute("INSERT INTO u VALUES ('A','d',NULL)")
    dfn = pd.DataFrame({"code": ["A"], "date": ["d"], "v": [0.0]})
    r4 = compare_frame(con, "u", dfn, ["code", "date"], ["v"],
                       time_col="date", window=("d", "d"))
    chk("④ NULL vs 0 算差异（null-safe）", r4["diff"] == 1, r4)

    # ⑤ 运行态列不参与比较：updated_at 不传进 cols ⇒ 不产生差异
    r5 = compare_frame(con, "t", df, ["code", "date"], ["close"],
                       time_col="date", window=("2026-01-02", "2026-01-02"))
    chk("⑤ 排除 updated_at ⇒ 仍判一致", r5["diff"] == 0, r5)

    # ⑥ 结果契约：七类计数 + 机器行
    res = Result("tencent", "1d", ("2026-01-02", "2026-01-02"))
    res.written, res.identical = 3, 4997
    res.add_failed(["000001.SZ"], n=1)
    line = res.line()
    chk("⑥ 契约行含七类 + failed_codes",
        all(k + "=" in line for k in CATEGORIES) and "failed_codes=[000001.SZ]" in line, line)
    con.close()
    return out


def _main() -> int:
    bad = 0
    tests = selftest()
    for name, ok, detail in tests:
        print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))
        bad += 0 if ok else 1
    print("PASS %d / FAIL %d" % (len(tests) - bad, bad))
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(_main())
