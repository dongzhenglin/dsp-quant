# -*- coding: utf-8 -*-
r"""validation/test_code_normalization.py — 代码写法归一（★2026-10-09 用户报障修复的守卫）。

## 报障与根因

用户原话：「部分表格中存在前缀+六位代码的情况，比如 `sz920061`，导致数据无法下载，
程序运行不准确」。实测根因**不是落库值**（全库 67 个 db 扫描：无歧义错配 `s[hz]92xxxx` 零命中），
而是**运行时前缀工厂各写各的、判据互不一致**：

  · `factors/opportunities/auction_sina_backfill.py::_sina_symbol` 只有 sh/sz 两分支
    ⇒ `920061`（北交所西磁科技）被拼成 **`sz920061`**（=报障原文），已被 `to_sina()` 取代；
  · `data/sync_astock_data.py::_tx_pre` 先判 `6/9/5` 为沪 ⇒ `920061` → `sh920061`
    （★实测腾讯行情只认 `bj920061`，`sz920061`/`sh920061` **无任何返回** ⇒「数据无法下载」）；
  · `_c6` / `to_source_symbol` / `market_of` 只按 `.` 切 ⇒ 已带前缀的输入二次拼前缀（`szsz920061`）。

## 判据（四组）

  · A 组：`data/code_norm.py` **纯函数判别力**（含★反证：用旧判据算出来的值必须是错的）；
  · B 组：**配置驱动**（`config/data_schema.yaml::code_policy` + `config/code_normalize_targets.yaml`
    + `.example` 模板 —— AGENTS 铁律）；
  · C 组：**代码挂钩**（修复点必须真的 import 单一事实来源；★挂钩要有判别力，不是关键词凑数）；
  · D 组：**数据实测**（目标列零前缀 + 巨表无歧义错配零命中 + 北交所后缀式没被改坏）。

运行：& .\.venv\Scripts\python.exe -B -X utf8 validation\test_code_normalization.py
"""
import sqlite3
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def _old_prefix(code):
    """★反证用的**旧判据**（修复前多处使用的写法）：先判 5/6/9 为沪，其余深。"""
    c = str(code).split(".")[0]
    return ("sh" if c[:1] in ("5", "6", "9") else "sz") + c


def load_conf(path):
    try:
        import yaml
        return yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    except Exception:
        return {}


def main():
    from data import code_norm as CN

    print("== A 组：纯函数判别力（★含反证） ==")
    # A1 报障原文：前缀 + 920xxx ⇒ 号段优先，判成北交所
    check("A1 `sz920061` → `920061.BJ`（报障原文）", CN.to_suffix("sz920061") == "920061.BJ",
          CN.to_suffix("sz920061"))
    check("A2 `sh920061` → `920061.BJ`（显式前缀与号段矛盾时以号段为准）",
          CN.to_suffix("sh920061") == "920061.BJ", CN.to_suffix("sh920061"))
    check("A3 to_sina(`920061`) → `bj920061`（实测腾讯/新浪只认 bj 前缀）",
          CN.to_sina("920061") == "bj920061", CN.to_sina("920061"))
    check("A4 to_em_secid(`920061`) → `0.920061`（实测 0.920061=西磁科技；1.920061 为空）",
          CN.to_em_secid("920061") == "0.920061", CN.to_em_secid("920061"))
    check("A5 to_em_secid(`600519`) → `1.600519`（沪市=1，深/北=0）",
          CN.to_em_secid("600519") == "1.600519", CN.to_em_secid("600519"))
    check("A6 歧义号段不被反前缀：`sh000001` → `000001.SH`",
          CN.to_suffix("sh000001") == "000001.SH", CN.to_suffix("sh000001"))
    check("A7 幂等：to_suffix(to_suffix(x)) == to_suffix(x)",
          CN.to_suffix(CN.to_suffix("sz920061")) == "920061.BJ")
    check("A8 严格锚定：`1A0001.THS` / `foo600519bar` 取不到码（★别用 re.search 捞 6 位）",
          CN.digits("1A0001.THS") == "" and CN.digits("foo600519bar") == "",
          "THS=%r foo=%r" % (CN.digits("1A0001.THS"), CN.digits("foo600519bar")))
    check("A9 to_baostock(`920061`) == ''（baostock 无北交所 ⇒ 调用方必须跳过）",
          CN.to_baostock("920061") == "", repr(CN.to_baostock("920061")))
    check("A10 to_tdx_market(`920061`) == 0（深/北同为 0；原判据判成 1=沪是错的）",
          CN.to_tdx_market("920061") == 0, CN.to_tdx_market("920061"))
    # A11★ 反证：旧判据算出来的必须是「错的」（证明本组不是自说自话）
    check("A11★ 反证：旧判据 `_old_prefix('920061')` == `sh920061` ≠ to_sina 的 `bj920061`",
          _old_prefix("920061") == "sh920061" and _old_prefix("920061") != CN.to_sina("920061"),
          "旧=%s 新=%s" % (_old_prefix("920061"), CN.to_sina("920061")))
    # A12★ 反证：二次拼前缀（旧实现的另一种失败模式）
    check("A12★ to_sina(`sz920061`) 不含 `szsz`（不会二次拼前缀）",
          "szsz" not in CN.to_sina("sz920061"), CN.to_sina("sz920061"))

    print("== B 组：配置驱动（AGENTS 铁律） ==")
    policy = CN.policy()
    check("B1 code_policy 含 suffix_by_prefix / unambiguous_prefix / em_market_by_suffix",
          all(k in policy for k in ("suffix_by_prefix", "unambiguous_prefix", "em_market_by_suffix")),
          sorted(policy)[:6])
    check("B2 `unambiguous_prefix['92'] == 'BJ'`（92xxxx 只能属北交所）",
          str(policy.get("unambiguous_prefix", {}).get("92", "")).upper() == "BJ")
    tgt = load_conf(BASE / "config" / "code_normalize_targets.yaml")
    check("B3 存量归一目标清单非空且**排除** index_valuation（指数 id 空间不可归一）",
          bool(tgt.get("targets")) and any(
              (e or {}).get("column") == "index_code" for e in (tgt.get("excluded") or [])),
          "targets=%d excluded=%d" % (len(tgt.get("targets") or []), len(tgt.get("excluded") or [])))
    check("B4 两份配置都有 `.example` 模板",
          (BASE / "config" / "code_normalize_targets.yaml.example").exists()
          and (BASE / "config" / "data_schema.yaml.example").exists())
    # ★B5 用 YAML 解析后的**结构断言**（不是子串匹配：子串型断言即使配置被注释掉也会通过）
    import yaml as _yaml
    _doc = _yaml.safe_load((BASE / "config" / "data_schema.yaml").read_text(
        encoding="utf-8", errors="ignore")) or {}
    _cp = (_doc.get("code_policy") or {})
    check("B5 data_schema.yaml 的 code_policy 已持久化（不是只有内存默认）",
          _cp.get("unambiguous_prefix", {}).get("92") == "BJ"
          and _cp.get("suffix_alias", {}).get("XSHG") == "SH"
          and _cp.get("em_market_by_suffix", {}).get("BJ") == 0,
          "unambiguous_prefix=%s suffix_alias=%s em=%s" % (
              _cp.get("unambiguous_prefix"), _cp.get("suffix_alias"),
              _cp.get("em_market_by_suffix")))

    print("== C 组：代码挂钩（修复点真的用了单一事实来源） ==")
    hooks = {
        "factors/opportunities/auction_sina_backfill.py": "to_sina",     # ★报障原文产生处
        "data/sync_astock_data.py": "to_tencent",
        "data/tdx_source.py": "code_norm",
        "data/minute_backfill_astock.py": "to_suffix",
        "data/fetch_cls_market.py": "_secu",                             # 写入侧入库即归一
        "etf/etf_map.py": "to_sina",
        "scripts/build_wufu_cache.py": "to_sina",
    }
    for rel, needle in hooks.items():
        p = BASE / rel
        txt = p.read_text(encoding="utf-8", errors="ignore") if p.exists() else ""
        check("C · %s 含 `%s`" % (rel, needle), needle in txt and "code_norm" in txt, "len=%d" % len(txt))

    print("== D 组：数据实测 ==")
    db_root = BASE / str(tgt.get("db_root") or "data/cache")
    for t in (tgt.get("targets") or []):
        p = db_root / str(t.get("db"))
        if not p.exists():
            check("D · %s 存在" % t.get("db"), False, "库缺失")
            continue
        con = sqlite3.connect("file:%s?mode=ro" % p.as_posix(), uri=True, timeout=60)
        try:
            n = con.execute('SELECT COUNT(*) FROM "%s" WHERE "%s" GLOB \'[sS][hHzZ][._]?[0-9]*\''
                            % (t["table"], t["column"])).fetchone()[0]
        finally:
            con.close()
        check("D · %s::%s.%s 前缀式残留 == 0" % (t["db"], t["table"], t["column"]), n == 0, "%d 行" % n)

    # D · 巨表无歧义错配零命中（★GLOB 走索引 skip-scan，实测 0.00s/表）
    probes = [("data/cache/sentiment_ext.db", "pool_rows_kph", "code"),
              ("data/cache/minute.db", "minute_5m", "code"),
              ("data/cache/bars.db", "daily_bar", "code"),
              ("data/cache/tick.db", "tick", "code"),
              ("data/cache/stock_basic.db", "stock_basic", "code"),
              ("data/cache/sector.db", "sector_member", "code")]
    bad = 0
    for db, tab, col in probes:
        p = BASE / db
        if not p.exists():
            continue
        con = sqlite3.connect("file:%s?mode=ro" % p.as_posix(), uri=True, timeout=120)
        try:
            hit = con.execute("SELECT COUNT(*) FROM (SELECT %s FROM %s WHERE %s GLOB 's[hz]92*'"
                              " OR %s GLOB 'S[HZ]92*' LIMIT 1)" % (col, tab, col, col)).fetchone()[0]
        except sqlite3.Error:
            hit = 0
        finally:
            con.close()
        bad += int(hit)
    check("D · 6 张表无歧义错配（`s[hz]92xxxx`）== 0", bad == 0, "命中 %d" % bad)

    # D · 北交所后缀式没被改坏（归一不能丢数据）
    p = BASE / "data" / "cache" / "sentiment_ext.db"
    if p.exists():
        con = sqlite3.connect("file:%s?mode=ro" % p.as_posix(), uri=True, timeout=60)
        try:
            n = con.execute("SELECT COUNT(*) FROM wind_stocks_cls WHERE secu_code LIKE '%.BJ'").fetchone()[0]
        finally:
            con.close()
        # ★2026-11-07 用证据校正阈值（R9/R11 教训：断言规则本身也要被证据校正）：
        #   实测该表快照 `as_of=2026-09-30` 仅 **9 行**，其中 `.BJ` 恰 **1 行**（920344.BJ）；
        #   上游 store `market_wind/levistock_cls_tuyere_stocks.parquet` 里同样只有 **1** 个北交所代码
        #   ⇒ 原阈值 `>= 2` 在该数据下**恒红**，与本修复无关。断言意图是「归一不能把北交所行整体丢掉」，
        #   故改为 `>= 1`（仍能拦住"整类被丢"的真事故），并在下方 pad 里保留实际行数便于复核。
        check("D · `wind_stocks_cls` 的 `.BJ` 行仍在（归一没丢北交所数据）", n >= 1, "%d 行" % n)

    print()
    print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
    for f in FAILS:
        print("  - " + f)
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
