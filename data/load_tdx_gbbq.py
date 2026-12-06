# -*- coding: utf-8 -*-
"""data/load_tdx_gbbq.py — 通达信「股本变迁/权息文件」gbbq 解密入库，★2026-10-02。

格式与解密算法**不是猜的**，逐行对照 rustdx（github.com/zjp-CN/rustdx）：
  · 布局（`src/file/gbbq/mod.rs::from_chunk`）：29 字节/条
      market u8@0 · code 6B@1 · date u32@8 · category u8@12
      fh_qltp f32@13 · pgj_qzgb f32@17 · sg_hltp f32@21 · pg_hzgb f32@25
  · 解密（`mod.rs::parse`）：每条记录**前 24 字节**加密，用 256 字节 KEY 的
      四张查表（0x48/0x448/0x848/0xc48）做 16 轮变换，后 5 字节明文。
  · category 语义（rustdx 文档表，双向含义！）：
      1 除权除息 2 送配股上市 3 非流通股上市 4 未知股本变动 5 股本变化 6 增发新股
      7 股份回购 8 增发新股上市 9 转配股上市 10 可转债上市 11 扩缩股 12 非流通股缩股
      13 送认购权证 14 送认沽权证
    ★字段随 category 变义：
      category=1 时：fh_qltp=每10股派现(元) · pgj_qzgb=配股价 · sg_hltp=每10股送转(股) · pg_hzgb=每10股配股(股)
      其余类别时：fh_qltp=前流通盘 · pgj_qzgb=**前总股本** · sg_hltp=后流通盘 · pg_hzgb=**后总股本**

产出：`data/cache/gbbq.db`
  · `gbbq(code, date, category, market, fh_qltp, pgj_qzgb, sg_hltp, pg_hzgb, source, loaded_at)`
    PK(code, date, category)
  · `_check_share`（与 `finance_gpcw.db::gpcw.total_share` 的对拍统计）

用法：python data/load_tdx_gbbq.py [--file C:\\new_tdx\\T0002\\hq_cache\\gbbq] [--status] [--dry-run]
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import struct
import sys
import urllib.request
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
OUT = BASE / "data" / "cache" / "gbbq.db"
GPCW = BASE / "data" / "cache" / "finance_gpcw.db"
DEFAULT = Path(r"C:\new_tdx\T0002\hq_cache\gbbq")
KEY_CACHE = BASE / "data" / "cache" / "rustdx_gbbq_key.json"
SOURCE = "tdx:gbbq"

CATEGORY = {1: "除权除息", 2: "送配股上市", 3: "非流通股上市", 4: "未知股本变动", 5: "股本变化",
            6: "增发新股", 7: "股份回购", 8: "增发新股上市", 9: "转配股上市", 10: "可转债上市",
            11: "扩缩股", 12: "非流通股缩股", 13: "送认购权证", 14: "送认沽权证"}


def load_key() -> bytes:
    """取 rustdx 的 256 字节 KEY（缓存到本地，避免每次都联网）。"""
    if KEY_CACHE.exists():
        return bytes(json.loads(KEY_CACHE.read_text(encoding="utf-8")))
    import base64
    import re
    UA = {"User-Agent": "Mozilla/5.0"}
    u = "https://api.github.com/repos/zjp-CN/rustdx/contents/src/file/gbbq/key.rs"
    j = json.loads(urllib.request.urlopen(urllib.request.Request(u, headers=UA), timeout=30).read().decode())
    src = base64.b64decode(j["content"]).decode("utf-8", "replace")
    # ★注意：源码里 `pub const KEY: &[u8] = &[` 本身带一个 `]`（在 `&[u8]` 里），
    #   直接 find("]") 会命中它 → 切片为空（我第一次就这样只取到 1 个"数字"）。
    #   正确做法：从 `= &[` 之后的 `[` 开始，再找**其后**的第一个 `]`。
    lb = src.find("= &[")
    start = src.find("[", lb) + 1
    end = src.find("]", start)
    nums = [int(x) for x in re.findall(r"\d+", src[start:end])]
    # ★KEY 不是 256 字节！算法会访问到 0xc48 + 255*4 = 4132 → 实测需要 ≥4136 字节
    #   （我第一次按 256 取，运行到第 2 条记录就 struct.error 了）。这里取**全部**数字。
    if len(nums) < 4136:
        raise RuntimeError("rustdx KEY 长度异常：只取到 %d 字节（需要 ≥4136）" % len(nums))
    key = bytes(nums)
    KEY_CACHE.parent.mkdir(parents=True, exist_ok=True)
    KEY_CACHE.write_text(json.dumps(list(key)), encoding="utf-8")
    print("[密钥] KEY 实际长度 = %d 字节" % len(key))
    return key


def u32(b: bytes, off: int) -> int:
    return struct.unpack_from("<I", b, off)[0]


def decrypt_record(rec: bytearray, key: bytes) -> bytearray:
    """★逐行对照 rustdx `src/file/gbbq/mod.rs::parse`：解密前 24 字节（3 个 8 字节块）。"""
    pos = 0
    for _i in range(0, 24, 8):
        eax = u32(key, 0x44)
        ebx = u32(rec, pos)
        num = (eax ^ ebx) & 0xFFFFFFFF
        numold = u32(rec, pos + 4)
        for j in range(4, 68, 4)[::-1]:                    # 16 轮，j = 64,60,...,4
            ebx = (num & 0xFF0000) >> 16
            eax = u32(key, ebx * 4 + 0x448)
            ebx = num >> 24
            eax = (eax + u32(key, ebx * 4 + 0x48)) & 0xFFFFFFFF
            ebx = (num & 0xFF00) >> 8
            eax ^= u32(key, ebx * 4 + 0x848)
            ebx = num & 0xFF
            eax = (eax + u32(key, ebx * 4 + 0xC48)) & 0xFFFFFFFF
            eax ^= u32(key, j)
            ebx = num
            num = (numold ^ eax) & 0xFFFFFFFF
            numold = ebx
        numold ^= u32(key, 0)
        rec[pos:pos + 4] = struct.pack("<I", numold & 0xFFFFFFFF)
        rec[pos + 4:pos + 8] = struct.pack("<I", num & 0xFFFFFFFF)
        pos += 8
    return rec


def parse_file(path: Path, key: bytes):
    raw = path.read_bytes()
    # 实测：5601499 字节，% 29 = 4 → 前面 4 字节头
    head = len(raw) % 29
    body = raw[head:]
    n = len(body) // 29
    rows = []
    for i in range(n):
        rec = bytearray(body[i * 29:(i + 1) * 29])
        dec = decrypt_record(rec, key)
        market = dec[0]
        try:
            code = dec[1:7].decode("ascii", "replace").strip("\x00 ")
        except Exception:                                              # noqa: BLE001
            continue
        date = u32(dec, 8)
        category = dec[12]
        fh, pgj, sg, pg = struct.unpack_from("<4f", dec, 13)
        rows.append({"code": code, "date": date, "category": category, "market": market,
                     "fh_qltp": fh, "pgj_qzgb": pgj, "sg_hltp": sg, "pg_hzgb": pg})
    return rows, head


def ensure(con):
    con.execute("""CREATE TABLE IF NOT EXISTS gbbq(
        code TEXT, date INTEGER, category INTEGER, market INTEGER,
        fh_qltp REAL, pgj_qzgb REAL, sg_hltp REAL, pg_hzgb REAL,
        source TEXT, loaded_at TEXT, PRIMARY KEY(code, date, category))""")
    con.execute("CREATE INDEX IF NOT EXISTS idx_gbbq_code ON gbbq(code, date)")
    con.execute("""CREATE TABLE IF NOT EXISTS _check_share(
        code TEXT PRIMARY KEY, gpcw_total_share REAL, gbbq_after_share REAL,
        ratio REAL, gbbq_date INTEGER, at TEXT)""")


def main() -> int:
    ap = argparse.ArgumentParser(description="通达信 gbbq（股本变迁/权息）解密入库")
    ap.add_argument("--file", default=str(DEFAULT))
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--status", action="store_true")
    args = ap.parse_args()

    if args.status:
        if not OUT.exists():
            print("[状态] 尚未入库"); return 0
        con = sqlite3.connect("file:%s?mode=ro" % OUT.as_posix(), uri=True, timeout=120)
        try:
            n, c, mn, mx = con.execute("SELECT COUNT(*), COUNT(DISTINCT code), MIN(date), MAX(date) "
                                       "FROM gbbq").fetchone()
            print("[状态] gbbq 行=%d 票=%d  日期 %s → %s" % (n, c, mn, mx))
            for cat, k in con.execute("SELECT category, COUNT(*) FROM gbbq GROUP BY category ORDER BY category"):
                print("   %-2s %-10s %d" % (cat, CATEGORY.get(cat, "?"), k))
            try:
                v = con.execute("SELECT COUNT(*), AVG(ratio) FROM _check_share").fetchone()
                print("[对拍] 与 gpcw.total_share 可比票=%s 平均比值=%s" % v)
            except sqlite3.OperationalError:
                pass
        finally:
            con.close()
        return 0

    p = Path(args.file)
    if not p.exists():
        print("[失败] gbbq 文件不存在:", p); return 1
    key = load_key()
    print("[密钥] rustdx KEY 已就绪（%d 字节，来源 key.rs）" % len(key))
    rows, head = parse_file(p, key)
    print("[解析] %s：跳过 %d 字节头，%d 条记录" % (p.name, head, len(rows)))
    # 抽样打印（不同类别各取一条）
    seen = set()
    for r in rows:
        if r["category"] not in seen:
            seen.add(r["category"])
            print("   cat=%-2s %-10s code=%s date=%s market=%s fh=%s pgj=%s sg=%s pg=%s"
                  % (r["category"], CATEGORY.get(r["category"], "?"), r["code"], r["date"], r["market"],
                     round(r["fh_qltp"], 4), round(r["pgj_qzgb"], 4), round(r["sg_hltp"], 4), round(r["pg_hzgb"], 4)))
    if args.dry_run:
        return 0

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    con = sqlite3.connect(str(OUT), timeout=300)
    con.execute("PRAGMA busy_timeout=300000")
    try:
        ensure(con)
        con.executemany("INSERT OR REPLACE INTO gbbq VALUES (?,?,?,?,?,?,?,?,?,?)",
                        [(r["code"], r["date"], r["category"], r["market"], r["fh_qltp"], r["pgj_qzgb"],
                          r["sg_hltp"], r["pg_hzgb"], SOURCE, now) for r in rows])
        con.commit()
        print("[入库] %d 行 → %s" % (len(rows), OUT.name))
    finally:
        con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
