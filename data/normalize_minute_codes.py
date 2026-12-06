# -*- coding: utf-8 -*-
r"""data/normalize_minute_codes.py — 把分钟载体的 `code` **统一成后缀式**，消除「裸码 / 裸码+后缀」并存。

## 为什么需要（2026-10-05 全资产扫描的结论）
`data/minute/backfill/{1m,5m}/*.parquet`（362 个文件）实测：
* 有 7,601 只**以裸码出现**、8,145 只**以后缀式出现**，其中 **7,601 只两种写法都出现过**；
* **单个文件内部是一致的，但文件之间不一致** ⇒ 跨日拼面板时同一只票会变成两只（因子产物里
  实测 899 只中招，全是三板码 `4xxxxx/8xxxxx/920xxx`，因为它们不在 `bars.db` 的映射表里）。

## 做法（数据驱动，不靠前缀规则猜）
1. **学习**：扫一遍所有目标文件，收集「任何出现过后缀式的 6 位 → 后缀式」（后者优先，多个后缀时取多数）。
2. **归一**：把每个文件里的裸码按学到的映射改写成后缀式。
3. **报告**：没学到映射的裸码保持原样并列出（不猜市场，避免错标）。

## 用法
```powershell
$py = "D:\DEEPSEEK\DSHQuant\.venv\Scripts\python.exe"
& $py -X utf8 data\normalize_minute_codes.py --scan      # 体检：多少文件 / 多少只受影响
& $py -X utf8 data\normalize_minute_codes.py --apply     # 归一（原子替换，逐文件备份可选）
```
**幂等**：已是后缀式的文件不动。**只改 `code` 列**，其余列与行序不变。
"""
from __future__ import annotations

import argparse
import glob
import os
import re
import shutil
import sys
from collections import Counter
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

import pyarrow as pa                                            # noqa: E402
import pyarrow.parquet as pq                                    # noqa: E402

PATTERNS = ('data/minute/backfill/1m/*.parquet', 'data/minute/backfill/5m/*.parquet')
BARE_RE = re.compile(r'^\d{6}$')
SUF_RE = re.compile(r'^(\d{6})\.([A-Z]{2})$')


def log(m: str) -> None:
    print(m, flush=True)


def learn(files: list[str]) -> dict:
    """{6 位: 后缀式} —— 从各文件出现过的后缀式学习；同 6 位多后缀时取出现次数最多者。"""
    votes: dict[str, Counter] = {}
    for f in files:
        try:
            cs = set(pq.read_table(f, columns=['code']).column('code').to_pylist())
        except Exception:
            continue
        for c in cs:
            m = SUF_RE.match(str(c))
            if m:
                votes.setdefault(m.group(1), Counter())[m.group(2)] += 1
    return {k: v.most_common(1)[0][0] for k, v in votes.items()}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--apply', action='store_true')
    ap.add_argument('--scan', action='store_true')
    ap.add_argument('--backup-dir', default='')
    args = ap.parse_args()

    files: list[str] = []
    for p in PATTERNS:
        files += sorted(glob.glob(str(BASE / p)))
    if not files:
        log('[错误] 没找到 backfill 文件')
        return 2
    log(f'目标文件 {len(files)} 个')

    learned = learn(files)
    log(f'学到 {len(learned):,} 个「6 位 → 后缀」映射（来自文件里已出现的后缀式）')

    bdir = Path(args.backup_dir) if args.backup_dir else (BASE / 'backups' / 'code_norm_20261005')
    changed = 0
    rows_fixed = 0
    unmatched = Counter()
    for f in files:
        p = Path(f)
        t = pq.read_table(f)
        codes = t.column('code').to_pylist()
        new = []
        nfix = 0
        for c in codes:
            s = str(c)
            if BARE_RE.match(s):
                suf = learned.get(s)
                if suf:
                    new.append(f'{s}.{suf}')
                    nfix += 1
                else:
                    new.append(s)
                    unmatched[s] += 1
            else:
                new.append(s)
        if nfix == 0:
            continue
        changed += 1
        rows_fixed += nfix
        if args.apply:
            bdir.mkdir(parents=True, exist_ok=True)
            if not (bdir / p.name).exists():
                shutil.copy2(p, bdir / p.name)
            idx = t.schema.get_field_index('code')
            t2 = t.set_column(idx, 'code', pa.array(new, type=t.schema.field(idx).type))
            tmp = p.with_suffix('.tmp.parquet')
            pq.write_table(t2, tmp)
            os.replace(tmp, p)
        log(f'  {"[改]" if args.apply else "[待改]"} {p.parent.name}/{p.name}: '
            f'裸码 {nfix:,} 行 → 后缀式')

    log(f'\n受影响文件 {changed}/{len(files)}；改写行数 {rows_fixed:,}')
    if unmatched:
        uniq = sorted(unmatched)
        log(f'★未学到映射、保持裸码的 6 位 {len(uniq):,} 个（不猜市场）：{uniq[:20]}')
    if not args.apply:
        log('\n[体检] 未改盘。加 --apply 执行（会先把原文件复制到 backups/code_norm_20261005/）。')
    else:
        log(f'\n[完成] 原文件备份在 {bdir}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
