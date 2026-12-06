# -*- coding: utf-8 -*-
r"""validation/test_derived_freshness.py — ★R228：衍生层新鲜度守卫（unified 链条断裂探测器）

背景：R207 发现「原始层有当日、衍生层停在 09-30」；R208/R220 定位为 `unified.db` 构建超时
      （`db_stats` 对 `minute_1m` 做 `COUNT(*)` 需 221 s，全量 418.9 s > 600 s 超时）。
      ⇒ 该故障表现为「衍生层与原始层的日期差越拉越大」。

判据：衍生层各表最大日期与原始层（`bars.db::daily_bar`）最大日期之差 <= LIMIT_DAYS ⇒ 通过；
      ★超过则判红（链条已断，需查 unified 步骤日志）。
★阈值取 30 天：既能容忍节假与短时停更，又能捕获"链条彻底断掉"。
★自缩：架构修好后仍有效（差值会回到 0~1 天），无需删除本守卫。
"""
import sqlite3
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / "data" / "cache"
LIMIT_DAYS = 30
TARGETS = [
    ("unified.db", "market_daily", "date"),
    ("unified.db", "timing_series", "date"),

    ("paper.db", "signal_curve", "date"),
]
BASELINE = ("bars.db", "daily_bar", "date")
# ★R379：**一次性重建产物**，不是日更序列 ⇒ 不进 TARGETS（否则恒红），改为**只登记、不判红**（水位直接查库或见 data_contract）。
#   依据：data/backfill_valuation_derived.py 与 build_valuation_from_gpcw.py 均为**一次性回填**
#   （补 baostock 2026-10-02 断供的 2,028 只缺口），config/tasks.yaml 里**无此写入方**；
#   data_contract.py 对同库 valuation_gpcw 明写 fetch_semantics: derived。
#   要让它变成日更序列：先在 config/tasks.yaml 给它排班，再把下面条目移回 TARGETS。
_ARTIFACTS = [
    ("valuation_derived.db", "valuation_derived", "date"),
    ("valuation_derived.db", "valuation_gpcw", "date"),
]

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def _d8(v):
    s = "".join(ch for ch in str(v or "") if ch.isdigit())
    return s[:8]


def gap_days(newer, older):
    """纯函数：两个 YYYYMMDD 相差天数（任一非法返回 None）。"""
    try:
        a = date(int(newer[:4]), int(newer[4:6]), int(newer[6:8]))
        b = date(int(older[:4]), int(older[4:6]), int(older[6:8]))
        return (a - b).days
    except Exception:
        return None


def verdict(gap, limit=LIMIT_DAYS):
    """纯函数：差值是否在容忍范围内。"""
    if gap is None:
        return False, "无法计算差值"
    if gap < 0:
        return False, "衍生层比原始层还新（%d 天，口径异常）" % gap
    return (gap <= limit), "相差 %d 天（阈值 %d）" % (gap, limit)


def max_date(dbn, tbl, col):
    p = CACHE / dbn
    if not p.exists():
        return None
    try:
        con = sqlite3.connect("file:" + p.as_posix() + "?mode=ro", uri=True)
        cols = [r[1].lower() for r in con.execute("PRAGMA table_info(%s)" % tbl)]
        if col not in cols:
            con.close()
            return None
        v = con.execute("SELECT MAX(%s) FROM %s" % (col, tbl)).fetchone()[0]
        con.close()
        return _d8(v)
    except Exception:
        return None


def main():
    # A 反证（判别力）：明显超阈必须判红；正常差值必须判绿
    check("A1 反证：45 天必须判红", verdict(45)[0] is False, verdict(45)[1])
    check("A2 反证：8 天必须判绿", verdict(8)[0] is True, verdict(8)[1])
    check("A3 反证：负数（衍生层更新）必须判红", verdict(-3)[0] is False, verdict(-3)[1])
    base = max_date(*BASELINE)
    check("B1 正路：原始层最大日期可取到", bool(base), base or "取不到")
    if base:
        for dbn, tbl, col in TARGETS:
            md = max_date(dbn, tbl, col)
            g = gap_days(base, md) if md else None
            ok, msg = verdict(g)
            check("B 正路：%s::%s" % (dbn, tbl), ok, "%s ｜ %s" % (md or "无", msg))
    print("")
    # ★R691：**部分运行不得遮蔽全量**（因子生命周期快照）。
    #   消费方（`live_api` / `factor_health_check`）按 mtime 取最新 `ui_data/factor_lifecycle_*.json`；
    #   而 `build_factor_lifecycle.py` 原先把 `--ids`/`--no-retired` 才当部分运行，
    #   **`--n-codes 60` 之类会被当成全量**，直接写 root 把 3.13 MB 全量遮成 1.18 MB 切片
    #   （实测 2026-11-27 05:06 我自己冒烟踩中）。
    #   现判据：root 里最新的那份必须 `n_codes ≥ 500`（真全量 800），否则红。
    _ui = ROOT / "data" / "factorpool" / "output" / "ui_data"
    _snaps = sorted(_ui.glob("factor_lifecycle_*.json"), key=lambda p: p.stat().st_mtime, reverse=True) \
        if _ui.exists() else []
    if not _snaps:
        check("B2 因子生命周期快照存在（root）", False, "ui_data 下没有 factor_lifecycle_*.json")
    else:
        import json as _json
        try:
            _d = _json.loads(_snaps[0].read_text(encoding="utf-8"))
            _n = int(_d.get("n_codes") or 0)
        except Exception as e:                                  # noqa: BLE001
            _n, _d = 0, {"err": type(e).__name__}
        check("B2 ★最新因子生命周期快照必须是全量口径（n_codes ≥ 500，防止部分运行遮蔽）",
              _n >= 500, "%s ｜ n_codes=%s" % (_snaps[0].name, _n))
        # ★R691：**行为**验证 —— `write(partial=True)` 必须落进 `ui_data/partial/`（而不是 root）。
        #   （原来这里写成 `exists() or True` 是恒真断言，被 R678 的教训提醒后改成真跑一次。）
        try:
            sys.path.insert(0, str(ROOT))
            from data.build_factor_lifecycle import write as _w_lc        # noqa: PLC0415
            _pp = _w_lc({"ok": True, "probe": "r691"}, partial=True)
            _ok_p = (_pp.parent.name == "partial" and _pp.parent.parent.name == "ui_data")
            try:
                _pp.unlink()                                              # 探针文件用完即删
            except OSError:
                pass
        except Exception as e:                                            # noqa: BLE001
            _ok_p, _pp = False, type(e).__name__
        check("B3 部分运行写入 ui_data/partial/（不落 root，不参与「最新」选择）", _ok_p, str(_pp))

        # ★R692：**审计不得留"永远红的死告警"** —— F2 原先 `glob("circ_mv*.csv")`，
    #   而那两个静态快照 2026-10-06 已收敛到 `hist_mv.db`、全仓无生产者 ⇒ 该 WARN 永不转绿。
    #   现改成活的不变量（mv_source.py 在 + 没有代码读静态 CSV），这里把它钉住：
    #   ① `data_audit.py` 必须含新判据名、且**不得**再 glob `circ_mv*.csv`；
    #   ② 全仓（排除 _tmp/vendor/backup）没有非注释行同时含 read_csv + circ_mv + .csv。
    _da = (ROOT / "risk" / "data_audit.py").read_text(encoding="utf-8", errors="ignore")
    # 只查**可执行行**（去掉 # 之后的内容）：审计源码的注释里会**引用**旧 glob 写法作病史说明，
    # 那是应该保留的证据，不能因此判红。
    _da_code = "\n".join(_l.split("#", 1)[0] for _l in _da.splitlines())
    _da_ok = ("市值来源收敛" in _da) and ('glob("circ_mv' not in _da_code)
    _bad_csv = []
    for _p in ROOT.rglob("*.py"):
        _rel = _p.relative_to(ROOT).as_posix()
        if _rel.startswith(("_tmp/", "vendor/")) or "/backup" in _rel:
            continue
        try:
            _t = _p.read_text(encoding="utf-8-sig", errors="ignore")
        except OSError:
            continue
        for _ln in _t.splitlines():
            _s = _ln.strip()
            if _s.startswith("#") or "read_csv" not in _s:
                continue
            if "circ_mv" in _s and ".csv" in _s:
                _bad_csv.append("%s: %s" % (_rel, _s[:50]))
    check("B4 ★市值来源收敛不变量（审计用活判据；且无代码再读静态 circ_mv CSV）",
          _da_ok and not _bad_csv,
          "audit 判据=%s ｜ 读静态 CSV %d 处%s" % (_da_ok, len(_bad_csv), ("：" + "；".join(_bad_csv[:2])) if _bad_csv else ""))
    print("")
    print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())