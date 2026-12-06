# -*- coding: utf-8 -*-
r"""data/refresh_official_calendar.py — 重建「离线权威交易日历」文件（★2026-11-16）

【为什么需要】
`config/params.yaml → data.trade_calendar.official_file` 指向
`data/cache/calendar/official_sse_2026.csv`，而 `data/trade_calendar.py` 的判据是
「配了离线文件 ⇒ 离线锁定」：**文件丢了 = 每一天都判 unknown**（设计上不偷偷联网），
于是 `data/incremental_daily_astock.py` 的写闸门全部 `[拒绝落库]`：

    2026-11-16 无法判定是否交易日（依据 unknown：离线日历无该日，官方排定表未覆盖或不可达）

实测（2026-11-16 20:3x）：该文件**不存在**（`data/cache/calendar/` 目录整空）⇒ 日线增量、
指数估值、一致预期快照全停摆，决策链停在 11-06 的数据日。
守卫 `validation/test_official_calendar_basis.py::F5b` 也直接报红。

【本脚本做什么】
从**深交所官方排定表**（`data/adata_source.py::official_trade_calendar`，359 天全量）
取整年数据 → 校验（365 天齐全 / 交易日数 / 每天都有 0|1）→ 写 CSV + `.meta.json`（含 sha256）。
纯离线回退：`--from-table` 用 `sector.db::trading_calendar_official` 落库副本重建（不联网）。

【用法】
    .venv\Scripts\python.exe -X utf8 data\refresh_official_calendar.py           # 联网取 2026 → 写文件
    .venv\Scripts\python.exe -X utf8 data\refresh_official_calendar.py --year 2027
    .venv\Scripts\python.exe -X utf8 data\refresh_official_calendar.py --from-table   # 离线（用落库副本）
    .venv\Scripts\python.exe -X utf8 data\refresh_official_calendar.py --check   # 只体检，不写

退出码：0 成功/已是最新；2 数据不完整（拒绝写坏文件）；3 取数失败。
"""
import argparse
import hashlib
import json
import sqlite3
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

CSV_REL = "data/cache/calendar/official_sse_2026.csv"      # 仅 --check 时的默认路径提示
SSE_NOTICE = "https://www.sse.com.cn/disclosure/dealinstruc/closed/"
EXPECT_DAYS = 365


def _cfg_path() -> Path | None:
    """读 config/params.yaml → data.trade_calendar.official_file（缺键 → None）。"""
    try:
        import yaml
        cfg = yaml.safe_load((BASE / "config" / "params.yaml").read_text(encoding="utf-8")) or {}
        rel = ((cfg.get("data") or {}).get("trade_calendar") or {}).get("official_file")
        if rel:
            return (BASE / str(rel)).resolve()
    except Exception:                                                 # noqa: BLE001
        pass
    return None


def fetch_online(year: int) -> dict:
    from data import adata_source
    rows = adata_source.official_trade_calendar(year=year)
    out = {}
    for r in rows or []:
        if isinstance(r, (list, tuple)):
            d, s = r[0], r[1]
        elif isinstance(r, dict):
            d, s = r.get("trade_date") or r.get("date"), r.get("trade_status")
        else:
            continue
        d8 = str(d).replace("-", "").strip()
        if len(d8) == 8 and d8.isdigit():
            out[d8] = bool(int(float(s)))
    return out


def fetch_table(year: int) -> dict:
    """离线回退：sector.db::trading_calendar_official（只覆盖写入过的年份）。"""
    db = BASE / "data" / "cache" / "sector.db"
    if not db.exists():
        return {}
    con = sqlite3.connect("file:%s?mode=ro" % db.as_posix(), uri=True, timeout=30)
    try:
        return {r[0]: bool(r[1]) for r in con.execute(
            "SELECT date, is_trading_day FROM trading_calendar_official WHERE substr(date,1,4)=?",
            (str(year),))}
    finally:
        con.close()


def build_text(rows: dict, year: int) -> tuple[str, int]:
    """(CSV 文本, 交易日数)；要求整年 365/366 天齐全。"""
    d0, d1 = date(year, 1, 1), date(year, 12, 31)
    need = EXPECT_DAYS if (d1 - d0).days + 1 == 365 else 366
    lines = ["trade_date,trade_status,day_week"]
    miss, tdays = [], 0
    cur = d0
    while cur <= d1:
        k = cur.strftime("%Y%m%d")
        if k not in rows:
            miss.append(k)
        else:
            v = 1 if rows[k] else 0
            tdays += v
            lines.append("%s,%d,%d" % (k, v, cur.isoweekday()))
        cur += timedelta(days=1)
    if miss or len(lines) - 1 != need:
        raise ValueError("数据不完整：缺 %d 天（如 %s），写出 %d 行（应 %d）"
                         % (len(miss), miss[:5], len(lines) - 1, need))
    return "\n".join(lines) + "\n", tdays


def write_files(path: Path, text: str, tdays: int, source: str) -> dict:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")             # LF：sha 与 guard 读法一致
    sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
    meta = {"sha256": sha, "rows": len(text.strip().splitlines()) - 1,
            "trading_days": tdays,
            "min": text.splitlines()[1].split(",")[0],
            "max": text.splitlines()[-1].split(",")[0],
            "source": source, "fetched_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "basis": {"sse_holiday_notice": SSE_NOTICE,
                      "note": "深交所官方排定表（adata monthList）逐日 trade_status；SSE 休市公告同口径"}}
    path.with_suffix(".meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1),
                                              encoding="utf-8", newline="\n")
    return meta


def check(path: Path | None) -> int:
    if path is None:
        print("✗ config/params.yaml 未配置 data.trade_calendar.official_file")
        return 2
    if not path.exists():
        print("✗ 离线权威日历不存在：%s" % path)
        print("  修：.venv\\Scripts\\python.exe -X utf8 data\\refresh_official_calendar.py")
        return 2
    txt = path.read_text(encoding="utf-8")
    lines = txt.strip().splitlines()
    meta_p = path.with_suffix(".meta.json")
    sha = hashlib.sha256(txt.encode("utf-8")).hexdigest()
    ok = len(lines) == EXPECT_DAYS + 1
    print("文件：%s" % path)
    print("行数：%d（表头 1 + 数据 %d，应 %d）" % (len(lines), len(lines) - 1, EXPECT_DAYS))
    if meta_p.exists():
        meta = json.loads(meta_p.read_text(encoding="utf-8"))
        print("meta：trading_days=%s sha256 匹配=%s" % (meta.get("trading_days"),
                                                       meta.get("sha256") == sha))
    else:
        print("✗ meta 缺失：%s" % meta_p)
        ok = False
    print("结论：%s" % ("✅ 健康" if ok else "✗ 异常"))
    return 0 if ok else 2


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--year", type=int, default=date.today().year)
    ap.add_argument("--from-table", action="store_true", help="不联网，用 sector.db 落库副本")
    ap.add_argument("--check", action="store_true", help="只体检，不写文件")
    ap.add_argument("--out", default="", help="输出路径（默认取 params.yaml 的 official_file）")
    a = ap.parse_args()

    path = Path(a.out) if a.out else _cfg_path()
    if a.check:
        return check(path)
    if path is None:
        print("✗ 取不到输出路径（params.yaml → data.trade_calendar.official_file）")
        return 3

    rows, src = {}, ""
    if not a.from_table:
        try:
            rows = fetch_online(a.year)
            src = "adata:official_trade_calendar(%d)" % a.year
        except Exception as e:                                        # noqa: BLE001
            print("! 联网取数失败：%s: %s" % (type(e).__name__, e))
    if len(rows) < EXPECT_DAYS:
        t = fetch_table(a.year)
        if len(t) >= len(rows):
            rows, src = t, "sector.db::trading_calendar_official(%d)" % a.year
    if not rows:
        print("✗ 拿不到官方排定表（联网 + 落库副本都空）")
        return 3
    try:
        text, tdays = build_text(rows, a.year)
    except ValueError as e:
        print("✗ %s" % e)
        return 2
    meta = write_files(path, text, tdays, src)
    print("✅ 已写 %s（%d 行 / 交易日 %d / sha256=%s）"
          % (path, meta["rows"], tdays, meta["sha256"][:16]))
    print("   来源：%s" % src)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
