# -*- coding: utf-8 -*-
"""data/ro_connect.py — 只读 sqlite 连接的统一入口（含**受守卫的** immutable 回退）

★本模块是「能不能用 immutable」的**唯一判据来源**（single source of truth）。
  其他模块（data/cache.py、data/health_check.py、data/audit_data_assets.py、
  data/check_consistency.py）一律调 `immutable_allowed()` / `connect_ro()`，
  不许再各写一份 `mode=ro&immutable=1`。

★★2026-10-04 D1【BLOCKER】沉默漏读（本模块原来的设计缺陷，已修）
  `?immutable=1` 的语义是「这个文件不会被并发写」，于是 SQLite **跳过加锁与变更检测**，
  包括**完全不读 `-wal`**。只要写入方（回填 / 日线增量 / 直接写主库的脚本）持有
  一个尚未 checkpoint 的 WAL，immutable 连接就会**静默少读已提交的行**（不报错）。
  本机受控实验（临时库，写连接保持打开、-wal = 32,992 B、已提交 1,500 行）：
      file:...?mode=ro&immutable=1  ->  OperationalError: no such table: t   （连表都看不到）
      file:...?mode=ro              ->  count=1500                            （正确）
  审计报告 §6 B1 的同款实验：已 checkpoint 1,000 行后再提交 500 行 →
      immutable=1 读到 1000 行（差 500 行，**不报任何错**）；mode=ro 读到 1500 行。
  生产风险面：`data/cache/holders.db` 的 `-wal` 实测 8.25 MB 非空（2026-10-04）。
  另一处**同类陷阱**：`PRAGMA journal_mode` 在 immutable 连接上对 WAL 库返回 `'delete'`
  （实测 immutable=delete / ro=wal）⇒ 审计/体检代码**不要**用 immutable 读 journal_mode。

★修法（本模块现在做什么）
  1. 回退顺序仍是 `mode=ro` → `mode=ro&immutable=1`，但 immutable **必须先过守卫**
     （`immutable_allowed()`，纯文件系统判据，不需要先打开数据库）：
        · `-wal` 非空  → 拒绝 immutable
        · `-journal` 非空（热日志）→ 拒绝 immutable
        · 数据库文件头第 18/19 字节 = 2（即 `PRAGMA journal_mode != 'delete'`）→ 拒绝 immutable
     拒绝时**不做 immutable 尝试**，并在最终异常里写明拒绝原因（不静默降级）。
  2. 守卫只使用「读文件头 + stat」，不用连接 —— 因为需要 immutable 兜底的场景
     恰恰是「连都连不上」，那时读不了 `PRAGMA journal_mode`。
  3. 代价（如实登记）：`bars.db` 是 WAL 库 ⇒ 现在**永远**走 `mode=ro`，不再享受
     immutable 的免锁收益。2026-10-04 实测 `mode=ro` 能正常打开 bars.db
     （`MAX(date)='2026-09-30'`，Lead 复核）⇒ 原注释里「mode=ro 打不开 bars.db」
     的前提**已过期**，immutable 属于过度使用。正确性 > 省一次锁等待。

★历史背景（保留，说明为什么曾有 immutable 兜底）
  2026-10-02 沙箱内 `bars.db`（7.53 GB）用普通 `mode=ro` 曾直接抛
  `unable to open database file`（已排除权限与文件锁；环境对该大文件的限制）。
  仓库里曾有 5~6 处自发写了同样的三元回退，本模块是它们的收敛入口。
  注意：该"打不开"多为**只读目录里无法创建 `-shm`**（WAL 库的常态），
  若此时 `-wal` 恰好非空，immutable 就读不到那些行 ⇒ 必须拒绝而不能兜底。

★并发写入窗口的旧教训（仍然有效）
  `data/rank_live.py:89-93` 记录：主库 bars.db 在「回填/日线增量」写入期间用 immutable 读，
  会读到**撕裂页** → `database disk image is malformed`（这个至少会报错）。
  本模块的设计是 immutable 只作"打不开"的兜底，**不作为常规路径**；
  写入窗口内并发读请显式 `allow_immutable=False`。

用法：
    from data.ro_connect import connect_ro, immutable_allowed
    con = connect_ro(BARS_DB, timeout=60)      # mode=ro → （守卫通过时）immutable
    try:
        df = pd.read_sql(sql, con, params=args)
    finally:
        con.close()
"""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path

__all__ = ["connect_ro", "cloud_placeholder", "immutable_allowed", "ro_modes", "ro_suffixes",
           "WAL_FILE_FORMAT"]

#: SQLite 文件头第 18/19 字节 == 该值 表示 journal_mode 是 WAL（见 SQLite file format §1.3）
WAL_FILE_FORMAT = 2

# 尝试顺序：普通只读（首选，带读锁且能看到 -wal）→ immutable 兜底（**须过守卫**）
URIS = ("mode=ro", "mode=ro&immutable=1")


def immutable_allowed(db) -> tuple[bool, str]:
    """`immutable=1` 是否安全？**纯文件系统判据**（不打开数据库）。

    返回 `(是否允许, 原因)`。原因无论允许与否都给，便于调用方写进日志/异常
    —— 「为什么没用 immutable」必须可解释，不能靠人猜。

    ★为什么不用 `PRAGMA journal_mode` 判断：需要 immutable 的场景就是「连不上」，
      连不上就读不了 pragma。文件头第 18/19 字节是**等价且不依赖连接**的判据
      （实测：24/54 个库该字节 = 2，与 `PRAGMA journal_mode='wal'` 一致）。
    """
    p = Path(db)
    if not p.exists():
        return False, f"库不存在：{p}"
    bad: list[str] = []

    # ① 未 checkpoint 的 WAL —— 这是"静默漏读已提交行"的直接成因
    for suf, what in (("-wal", "未 checkpoint 的 WAL"), ("-journal", "热回滚日志")):
        f = p.parent / (p.name + suf)
        try:
            if f.exists() and f.stat().st_size > 0:
                bad.append(f"{f.name} 非空（{f.stat().st_size} B，{what}）")
        except OSError:
            bad.append(f"{f.name} 无法 stat（保守拒绝）")

    # ② 文件头 journal_mode != 'delete'（= WAL / WAL2）—— 按任务口径一律拒绝：
    #    WAL 库即使 -wal 当前为空，也只是"此刻恰好 checkpoint 过"，
    #    写入方随时会重新生成未 checkpoint 的 WAL，immutable 连接不会重读文件头。
    try:
        with open(p, "rb") as fh:
            head = fh.read(20)
        if len(head) >= 20 and (head[18] == WAL_FILE_FORMAT or head[19] == WAL_FILE_FORMAT):
            bad.append("文件头第 18/19 字节=2（journal_mode=WAL，PRAGMA 在 immutable 下会误报 'delete'）")
    except OSError as e:
        bad.append(f"读文件头失败（保守拒绝）：{e}")

    if bad:
        return False, "immutable 被拒绝：" + "；".join(bad)
    return True, "允许 immutable：无 -wal/-journal 且文件头非 WAL（数据全在主文件里）"


def ro_modes(db, allow_immutable: bool = True) -> tuple[list[str], str]:
    """给出**本库实际可用**的只读 URI 模式串列表 + immutable 的判定说明。"""
    modes = ["mode=ro"]
    if not allow_immutable:
        return modes, "调用方显式 allow_immutable=False"
    ok, why = immutable_allowed(db)
    if ok:
        modes.append("mode=ro&immutable=1")
    return modes, why


def ro_suffixes(db, allow_immutable: bool = True, bare_fallback: bool = True) -> tuple[list[str], str]:
    """给**自建降级链**用的 URI 后缀候选（`?mode=ro` …）+ immutable 的判定说明。

    ★★2026-10-08 R46：本仓曾有 **6 处**各自手写「`?mode=ro` → `?mode=ro&immutable=1` → 裸连接」
      的三级回退，**绕过了本模块的 immutable 守卫** —— 正是 R38 立下的
      「同一判据只能有一份实现」要禁止的形态（本链追过 8 次的最常见缺陷类）。
    ★本函数让那些回退链**只改一行**即可接上守卫，而判据仍只有 `immutable_allowed()` 一份。

    返回 `(后缀列表, 判定说明)`；后缀直接拼在 `file:<path>` 之后（`""` = 裸连接兜底）。
    """
    modes, why = ro_modes(db, allow_immutable=allow_immutable)
    out = ["?" + m for m in modes]
    if bare_fallback:
        out.append("")
    return out, why


#: Windows 云文件（华为家庭存储 / OneDrive 等云盘重定向）的「占位未下载」属性位。
_ATTR_OFFLINE = 0x1000
_ATTR_RECALL_ON_OPEN = 0x40000
_ATTR_RECALL_ON_DATA_ACCESS = 0x400000


def cloud_placeholder(p) -> str:
    """`p` 是不是**云盘占位（dehydrated）**文件 → 返回人话说明；本地实体文件返回 `''`。

    ★2026-11-16 事故（本机）：`data/cache/` 的 `finance.db / tick.db / moneyflow_board.db /
      etf_nt.db / avg_price.db` 与 `data/migration/migration_manifest.json` 被华为云盘
      「空间优化」变成占位文件（属性 `RecallOnDataAccess`）。`os.path.exists()` 仍是 True，
      但第一次读就抛 `OSError: [Errno 22] / disk I/O error / The cloud file provider is not running`
      ⇒ 表现成「SQLite 库坏了」「只读打开失败」，把排查带偏（真因是**云盘客户端没联网/没下回来**）。
    这里把属性位翻成人话，供 `connect_ro()` 报错与诊断脚本共用（判据只此一份）。
    """
    if os.name != "nt":
        return ""
    try:
        import ctypes
        attrs = ctypes.windll.kernel32.GetFileAttributesW(str(p))
        if attrs in (-1, 0xFFFFFFFF):
            return ""
        flags = attrs & (_ATTR_OFFLINE | _ATTR_RECALL_ON_OPEN | _ATTR_RECALL_ON_DATA_ACCESS)
        if flags:
            names = []
            if attrs & _ATTR_OFFLINE:
                names.append("Offline")
            if attrs & _ATTR_RECALL_ON_OPEN:
                names.append("RecallOnOpen")
            if attrs & _ATTR_RECALL_ON_DATA_ACCESS:
                names.append("RecallOnDataAccess")
            return ("云盘占位文件未下载（dehydrated：%s）→ 打开「华为家庭存储」客户端联网恢复，"
                    "或从本地副本替换（参考 _tmp/backup_*/）" % ",".join(names))
    except Exception:                                                  # noqa: BLE001
        return ""
    return ""


def connect_ro(db, timeout: float = 60, verify: bool = True,
               allow_immutable: bool = True) -> sqlite3.Connection:
    """以只读方式连接 sqlite，逐级回退；全部失败则抛最后一个异常（附全部尝试）。

    db             : 数据库路径（str | Path）
    timeout        : sqlite busy timeout（秒）—— 并发写入时普通 mode=ro 会按此等待
    verify         : 是否执行 `SELECT 1` 真正验证可读（默认 True，避免"连上了但读不了"的假成功）
    allow_immutable: 是否**允许**immutable 兜底。**写入窗口内并发读请传 False**。
                     注意：即便为 True，也仍要过 `immutable_allowed()` 守卫
                     ——「有未 checkpoint 的 WAL」时一律拒绝，不会静默漏读。
    """
    p = Path(db)
    if not p.exists():
        raise FileNotFoundError(f"数据库不存在：{p}")
    posix = p.as_posix()
    modes, why = ro_modes(p, allow_immutable=allow_immutable)
    errors = []
    for mode in modes:
        uri = f"file:{posix}?{mode}"
        con = None
        try:
            con = sqlite3.connect(uri, uri=True, timeout=timeout)
            if verify:
                con.execute("SELECT 1").fetchone()
            return con
        except sqlite3.Error as e:
            errors.append(f"{mode}: {e}")
            if con is not None:
                try:
                    con.close()
                except Exception:
                    pass
    hint = cloud_placeholder(p)      # ★2026-11-16：把「云盘占位」翻译成人话（见函数注释）
    raise sqlite3.OperationalError(
        f"只读打开失败（已尝试 {len(modes)} 种方式）：{p} | " + " || ".join(errors)
        + f" || {why}" + (f" || ★{hint}" if hint else ""))


if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    for arg in sys.argv[1:]:
        ok, why = immutable_allowed(arg)
        con = connect_ro(arg, timeout=30)
        n = con.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()[0]
        print(f"{arg}: OK objects={n} | immutable_allowed={ok} | {why}")
        con.close()
