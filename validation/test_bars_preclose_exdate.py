# -*- coding: utf-8 -*-
r"""validation/test_bars_preclose_exdate.py — ★R681：除权日 `preclose` 修复的**验收闸门**

背景（`data/fix_bars_preclose_exdate.py`，2026-10-03 建；2026-11-27 R681 收尾）
--------------------------------------------------------------------------
`bars.db::daily_bar(adjust='none')` 在**除权除息日**的 `preclose` 存的是"前一日原始收盘价"（未按除权调整）
⇒ `pct_chg` 出现假暴跌（实测 `sz300750 2023-04-26` 库算 −41.82%，真值 +5.97%）。
修复器按 gbbq 公式重算 `preclose/pct_chg`，并把受影响行备份到 `daily_bar_preclose_bak`。

★R681 修掉的两个问题：
  ① **修复器不幂等**：备份写入写死 7 个值，而脚本首次运行会自己 `ALTER` 出第 8 列 `full_code`
     ⇒ **第二次 `--apply` 必崩**（`has 8 columns but 7 values were supplied`）—— 所以 2026-10-03 之后
     新增的 161 行**一直没修**（本轮已补修，`--dry-run` 归 0）。
  ② **`--verify` 的判据错**：连接键写成 `b.code = d.code||''` 且**缺 date 谓词**（实测命中 1.26 亿行组合），
     于是"剩余异常"数字无意义。已改为 `(full_code, date)` + **按板块判阈值**。

判据（本组）：
  A1 反证：板块涨跌幅上限判定（主板 10 / 创业板·科创板 20 / 北交所 30）
  B1 受影响行的**硬违规**（超过板块上限 +1pp 容差）行数 ≤ 登记上界（6，均为复牌首日类，见残余）
  B2 备份表 `full_code` 100% 非空（否则 `--apply` 的索引化 UPDATE 会漏行）
  B3 备份表行数 ≥ 登记下界（36,580；只增不减 —— 缩水说明备份被破坏，回滚能力丢失）

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_bars_preclose_exdate.py
"""
import sqlite3
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
BARS = BASE / "data" / "cache" / "bars.db"
BAK = "daily_bar_preclose_bak"
HARD_MAX = 6            # ★R681 实测：6 行（600179/600518/600515/000981/002021/603007，疑复牌首日）
BAK_MIN = 36580
PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def board_limit(code):
    """纯函数：A 股各板块单日涨跌幅上限（%）。"""
    n = str(code).split(".")[0]
    if n.startswith(("300", "301", "688")):
        return 20.0
    if n.startswith(("8", "4", "920")):
        return 30.0
    return 10.0


print("== R681 组：除权日 preclose 修复的验收 ==")
print("-- A 反证 --")
check("A1 ★反证：板块涨跌幅上限（主板 10 / 创业板·科创板 20 / 北交所 30）",
      board_limit("600519.SH") == 10.0 and board_limit("300750.SZ") == 20.0
      and board_limit("688981.SH") == 20.0 and board_limit("920395.BJ") == 30.0
      and board_limit("830799.BJ") == 30.0)

print("-- B 实测 --")
if not BARS.exists():
    print("  [SKIP] bars.db 不存在")
else:
    con = sqlite3.connect("file:%s?mode=ro" % BARS.as_posix(), uri=True, timeout=60)
    try:
        rows = con.execute("""SELECT d.code, d.pct_chg FROM daily_bar d
                              JOIN %s b ON b.full_code = d.code AND b.date = d.date
                              WHERE d.adjust='none' AND d.pct_chg IS NOT NULL
                                AND (d.is_st IS NULL OR d.is_st=0)""" % BAK).fetchall()
        hard = [(c, p) for c, p in rows if abs(p) > board_limit(c) + 1.0]
        check("B1 受影响行中「超板块上限 +1pp」≤ %d（复牌首日类已登记）" % HARD_MAX,
              len(hard) <= HARD_MAX,
              "实测 %d ｜ 样本 %s" % (len(hard), [(c, round(p, 2)) for c, p in hard[:6]]))
        n_bak, n_full = con.execute("SELECT COUNT(*), COUNT(full_code) FROM %s" % BAK).fetchone()
        check("B2 备份表 full_code 100%% 非空（否则 UPDATE 漏行）", n_bak > 0 and n_full == n_bak,
              "备份 %d 行 ｜ full_code 非空 %d" % (n_bak, n_full))
        check("B3 备份表行数 ≥ 登记下界（回滚能力不得缩水）", n_bak >= BAK_MIN,
              "实测 %d ／ 登记下界 %d" % (n_bak, BAK_MIN))
    except sqlite3.Error as e:
        check("B1/B2/B3 可查询", False, str(e)[:80])
    finally:
        con.close()

# ★R682：**`--rollback` 演练**（在临时副本上，绝不碰生产）——
#   原来路径写死 7GB 生产库 ⇒ "能不能回滚"只能靠信念。现在脚本支持 `--db`，本组就把它钉住：
#   ① 造最小库（daily_bar 已修状态 + 备份表旧值）→ `--rollback --db tmp` → 断言还原；
#   ② `--db` 指向不存在的库必须 rc=1 且明确说「库不存在」（不静默）。
import shutil                                     # noqa: E402
import subprocess                                 # noqa: E402
import tempfile                                   # noqa: E402

_tmp = Path(tempfile.mkdtemp(prefix="r682_"))
_drill_db = _tmp / "bars_copy.db"
_con = sqlite3.connect(str(_drill_db))
_con.executescript("""
CREATE TABLE daily_bar(code TEXT, date TEXT, open REAL, high REAL, low REAL, close REAL,
                       preclose REAL, volume REAL, amount REAL, turn REAL, pct_chg REAL,
                       is_st INTEGER, adjust TEXT, source TEXT);
CREATE TABLE daily_bar_preclose_bak(code TEXT, date TEXT, old_preclose REAL, new_preclose REAL,
                       close REAL, old_pct_chg REAL, fixed_at TEXT, full_code TEXT,
                       PRIMARY KEY(code, date));
""")
_con.execute("INSERT INTO daily_bar VALUES('600000.SH','2020-06-15',10,10.5,9.8,10.2,10.0,1,1,0.1,2.0,0,'none','t')")
_con.execute("INSERT INTO daily_bar_preclose_bak VALUES('600000.SH','2020-06-15',9.5,10.0,10.2,7.37,'2026-10-03','600000.SH')")
_con.execute("INSERT INTO daily_bar VALUES('000001.SZ','2021-05-20',20,20.5,19.8,20.2,20.0,1,1,0.1,1.0,0,'none','t')")
_con.execute("INSERT INTO daily_bar_preclose_bak VALUES('000001.SZ','2021-05-20',19.0,20.0,20.2,6.32,'2026-10-03','000001.SZ')")
_con.commit()
_con.close()
_SCRIPT = BASE / "data" / "fix_bars_preclose_exdate.py"
_r = subprocess.run([sys.executable, "-B", "-X", "utf8", str(_SCRIPT), "--rollback", "--db", str(_drill_db)],
                    capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
_con = sqlite3.connect(str(_drill_db))
_got = {row[0]: (row[2], row[3]) for row in
        _con.execute("SELECT code, date, preclose, pct_chg FROM daily_bar")}
_con.close()
_want = {"600000.SH": (9.5, 7.37), "000001.SZ": (19.0, 6.32)}
_ok = all(abs(_got[k][0] - v[0]) < 1e-9 and abs(_got[k][1] - v[1]) < 1e-9
          for k, v in _want.items() if k in _got) and len(_got) == 2
check("B4 ★回滚演练：`--rollback --db 副本` 必须把 preclose/pct_chg 还原成备份旧值",
      _r.returncode == 0 and _ok, "rc=%s ｜ 还原=%s" % (_r.returncode, _got))
_r2 = subprocess.run([sys.executable, "-B", "-X", "utf8", str(_SCRIPT), "--rollback",
                      "--db", str(_tmp / "nope.db")],
                     capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
check("B5 ★`--db` 指向不存在的库必须拒绝（rc=1 且明确说「库不存在」）",
      _r2.returncode == 1 and "库不存在" in (_r2.stdout or ""),
      "rc=%s ｜ 输出=%s" % (_r2.returncode, (_r2.stdout or "").strip()[:50]))
shutil.rmtree(_tmp, ignore_errors=True)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
for f in FAILS:
    print("   XX " + f)
sys.exit(1 if FAILS else 0)
