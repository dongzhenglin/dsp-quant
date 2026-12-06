# -*- coding: utf-8 -*-
r"""data/schema_registry.py — 字段统一「单一事实来源」的读取与执行层。

配套 `config/data_schema.yaml`（唯一的字段规范；不在代码里硬编码字段清单）。
提供四件事：
  1. `normalize_columns(df, name)`  —— 列名归一（把 `date/日期/vol/turnover...` 映射成标准概念名）
  2. `standardize(df, schema_id)`   —— 补齐缺列 + 类型强转 + 按 columns 排序输出（写出前必走）
  3. `validate(df, schema_id)`      —— 守门：缺列/类型/空值/主键重复/代码写法/取值，返回违规列表
  4. `validate_file(path)` / CLI    —— 按 `paths` 绑定自动找 schema，扫/改 parquet 载体

设计约束（本仓铁律）
* 会变的东西（别名、类型、列序、守门规则）全在 YAML；本文件只做「读规范 → 执行」。
* `standardize` **不丢列**：schema 里声明的列一律保留，缺的补 NULL；未声明的列默认保留（`strict=False` 时）。
* 代码写法：规范要求**后缀式**；裸码按 bars.db 映射表补后缀，查不到再按 `suffix_by_prefix` 兜底。

用法
----
    python data\schema_registry.py --list                     # 列出 schema 与绑定
    python data\schema_registry.py --validate                 # 校验所有已登记载体
    python data\schema_registry.py --validate --glob 'data/minute/backfill/1m/*.parquet'
    python data\schema_registry.py --fix --apply              # 把不符合 schema 的载体改齐（带备份）
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import shutil
import sqlite3
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

import pyarrow as pa                                            # noqa: E402
import pyarrow.parquet as pq                                    # noqa: E402

SCHEMA_FILE = BASE / 'config' / 'data_schema.yaml'
BARS_DB = BASE / 'data' / 'cache' / 'bars.db'
BARE_RE = re.compile(r'^\d{6}$')
SUF_RE = re.compile(r'^\d{6}\.[A-Z]{2}$')
_CODE_MAP: dict = {}


def load_schema(path: Path | None = None) -> dict:
    import yaml
    p = path or SCHEMA_FILE
    return yaml.safe_load(p.read_text(encoding='utf-8'))


# ---------------------------------------------------------------- 代码归一
def _code_map() -> dict:
    """{6 位: '000001.SZ'}，来自 bars.db 的**后缀式**标的清单（进程内缓存）。"""
    if _CODE_MAP:
        return _CODE_MAP
    m = {}
    try:
        # ★2026-11-21（守卫 immutable_guard_c 的 A1/C2 实测红）：bars.db 是 **WAL 库**，
        #   `?immutable=1` 让 SQLite 跳过变更检测、**完全不读 `-wal`** ⇒ 静默少读已提交行
        #   （`data/ro_connect.py` 头部有受控实验：已 checkpoint 1000 行 + 再提交 500 行 ⇒ 只读到 1000）。
        #   改走仓内**唯一判据入口** `connect_ro()`（内部先 `immutable_allowed()` 判 WAL/-wal/-journal）。
        from data.ro_connect import connect_ro
        con = connect_ro(BARS_DB, timeout=10)
        for (c,) in con.execute("SELECT DISTINCT code FROM daily_bar"):
            c = str(c).upper()
            if len(c) == 9 and c[6] == '.' and c[:6].isdigit() and c[7:] in ('SZ', 'SH', 'BJ'):
                m.setdefault(c[:6], c)
        con.close()
    except Exception:
        pass
    _CODE_MAP.update(m)
    return _CODE_MAP


def stock_code_regex(spec: dict | None = None) -> "re.Pattern":
    """规范允许的**个股**代码正则（`code_policy.allowed_patterns` 驱动）。

    ★2026-10-05：供应商年度 zip 的分钟数据里混入了 204 个同花顺内部**指数**码
      （`1A0001.THS` / `1B0001.THS` …，实测 backfill/1m 有 737,460 行），它们既不是裸码也不是
      股票后缀式，却一路流进因子产物（kline5m 15,910 行 / intraday_v2 7,140 行），
      **把指数当成股票算了因子**。本函数提供统一的"只允许个股码"判据，供各入口过滤。
    """
    spec = spec or load_schema()
    pats = (spec.get('code_policy') or {}).get('allowed_patterns') or [r'^\d{6}\.(SZ|SH|BJ)$']
    return re.compile('|'.join('(?:%s)' % p for p in pats))


_PRE_RE = re.compile(r"^(SH|SZ|BJ)[._]?(\d{6})$")
_SUF_ANY_RE = re.compile(r"^(\d{6})\.([A-Z]{2,4})$")


def normalize_code(code, spec: dict) -> str:
    """把任意写法的代码归一到规范的**后缀式**（`code_policy` 驱动）。

    ★2026-10-09 Q1（用户报障 `sz920061` 导致下载失败）的三条规则：
      ① 后缀别名先归一（`XSHG`→`SH`、`XSHE`→`SZ`、`BJSE`→`BJ`）；
      ② **前缀式**也要归一（`sz920061` / `SH.600519` / `bj_920061`），且
         `unambiguous_prefix` **优先于显式前缀**（`sz920061` 与 `sh920061` 都判成 `920061.BJ`）；
      ③ 幂等：归一结果再归一不变。
    """
    c = str(code).strip().upper()
    alias = {str(k).upper(): str(v).upper() for k, v in (spec.get("suffix_alias") or {}).items()}
    m = _SUF_ANY_RE.match(c)
    if m:
        return f"{m.group(1)}.{alias.get(m.group(2), m.group(2))}"
    m = _PRE_RE.match(c)
    if m:
        pfx, d = m.group(1), m.group(2)
        unamb = spec.get("unambiguous_prefix") or {}
        suf = ""
        for k in sorted((str(x) for x in unamb), key=len, reverse=True):
            if d.startswith(k):
                suf = str(unamb[k]).upper()
                break
        return f"{d}.{suf or pfx}"
    if BARE_RE.match(c):
        got = _code_map().get(c)
        if got:
            return got
        # 兜底：前缀规则（配置里给，代码不硬编码）
        pref = spec.get('suffix_by_prefix') or {}
        for k in sorted(pref, key=len, reverse=True):
            if c.startswith(k):
                return f'{c}.{pref[k]}'
        return c
    return c


# ---------------------------------------------------------------- 列名对齐
def align_columns(df, schema: dict, spec: dict):
    """把**别名列**改名成 schema 声明的**标准列名**。

    ★两条铁律（2026-10-05 踩坑后固化）：
      1. **只改 schema 声明过的列**（`schema['columns']`）—— 绝不因为配置里有个概念名
         就凭空造出 `代码`/`开` 这种中名列（当时写坏 15 个文件，已从备份还原）。
      2. **只在标准列名缺席、且别名在场时**改名；同一别名只认一次。
    """
    names = spec.get('canonical_names') or {}
    ren = {}
    for target in (schema.get('columns') or []):
        if target in df.columns:
            continue
        for alias in (names.get(target) or []):
            if alias in df.columns and alias not in ren:
                ren[alias] = target
                break
    return df.rename(columns=ren) if ren else df


# ---------------------------------------------------------------- 标准化
def standardize(df, schema: dict, spec: dict | None = None, strict: bool = False):
    """按 schema 补齐缺列 + 类型强转 + 列序对齐。**写出前必须调用。**"""
    import pandas as pd
    spec = spec or load_schema()
    cols = list(schema['columns'])
    dt = dict(schema.get('dtypes') or {})
    out = align_columns(df, schema, spec)
    for c in cols:
        if c not in out.columns:
            out[c] = pd.NA
    if strict:
        out = out[cols].copy()
    else:
        extra = [c for c in out.columns if c not in cols]
        out = out[cols + extra].copy()
    for c in cols:
        want = dt.get(c)
        if want is None:
            continue
        try:
            if want == 'string':
                out[c] = out[c].astype('string')
            elif want == 'double':
                out[c] = pd.to_numeric(out[c], errors='coerce').astype('float64')
            elif want == 'int64':
                out[c] = pd.to_numeric(out[c], errors='coerce').astype('Int64')
        except Exception:
            pass
    if 'code' in out.columns:
        out['code'] = out['code'].map(lambda c: normalize_code(c, spec.get('code_policy') or {}))
    sb = schema.get('sort_by')
    if sb and all(c in out.columns for c in sb):
        out = out.sort_values(list(sb)).reset_index(drop=True)
    return out


# ---------------------------------------------------------------- 守门
def validate(df, schema: dict, spec: dict | None = None) -> list[str]:
    """返回违规清单（空 = 通过）。schema 的 `required`/`checks` 驱动。"""
    import pandas as pd
    spec = spec or load_schema()
    bad = []
    for c in schema.get('required', []):
        if c not in df.columns:
            bad.append(f'缺列: {c}')
    for rule in schema.get('checks', []) or []:
        if 'no_null' in rule:
            for c in rule['no_null']:
                if c in df.columns and int(df[c].isna().sum()) > 0:
                    bad.append(f'{c} 有 {int(df[c].isna().sum()):,} 个空值')
        if 'unique_key' in rule:
            keys = [c for c in rule['unique_key'] if c in df.columns]
            if len(keys) == len(rule['unique_key']) and len(df):
                d = int(df.duplicated(subset=keys).sum())
                if d:
                    bad.append(f'主键 {keys} 重复 {d:,} 行')
        if 'code_pattern' in rule and 'code' in df.columns and len(df):
            rx = re.compile(rule['code_pattern'])
            n = int(sum(1 for c in df['code'].head(200000) if not rx.match(str(c))))
            if n:
                bad.append(f'code 写法不符 {rule["code_pattern"]}: {n:,} 行（抽样前 20 万）')
        if 'value_positive' in rule:
            for c in rule['value_positive']:
                if c in df.columns and len(df):
                    n = int((pd.to_numeric(df[c], errors='coerce') <= 0).sum())
                    if n:
                        bad.append(f'{c} 有 {n:,} 行 <= 0')
    return bad


# ---------------------------------------------------------------- 载体绑定
def resolve_schema(path: str, spec: dict) -> tuple[str | None, dict | None]:
    """载体路径 → (schema_id, schema)。glob 一律按**相对 BASE** 比对。"""
    import fnmatch
    p = str(path).replace('\\', '/')
    try:
        p = str(Path(path).resolve().relative_to(BASE)).replace('\\', '/')
    except Exception:
        pass
    for ent in spec.get('paths') or []:
        g = str(ent['glob']).replace('\\', '/')
        if fnmatch.fnmatch(p, g):
            return ent['schema'], spec['schemas'][ent['schema']]
    return None, None


def validate_file(path: str, spec: dict | None = None) -> tuple[str | None, list[str]]:
    spec = spec or load_schema()
    sid, sch = resolve_schema(path, spec)
    if sch is None:
        return None, ['未在 config/data_schema.yaml 的 paths 里登记']
    import pandas as pd
    df = pq.read_table(path).to_pandas()
    return sid, validate(df, sch, spec)


def fix_file(path: str, spec: dict, backup_dir: Path, drop_bad_code: bool = False) -> bool:
    """把文件改齐到 schema（补列/类型/列序/代码写法）；有变化才落盘。

    ★schema 里标 `no_fix: true` 的（如分钟因子产物——列集合由生成器定义）只校验、不改。
    ★`drop_bad_code=True` 时，额外**删除** code 不符合 `code_pattern` 的行
      （实测：供应商年度 zip 把 204 个同花顺内部指数码 `1A0001.THS` 混进了个股分钟载体，
        backfill/1m 有 737,460 行；指数应归 `data/minute/index/`，不该留在个股载体里）。
    """
    sid, sch = resolve_schema(path, spec)
    if sch is None or sch.get('no_fix'):
        return False
    df = pq.read_table(path).to_pandas()
    before_cols = list(df.columns)
    before_rows = len(df)
    if drop_bad_code:
        rx = stock_code_regex(spec)
        df = df[df['code'].map(lambda c: bool(rx.match(str(c))))].reset_index(drop=True)
    out = standardize(df, sch, spec)
    changed = list(out.columns) != before_cols or len(out) != before_rows
    if not changed and 'code' in out.columns and 'code' in df.columns:
        changed = not out['code'].equals(df['code'].astype('string'))
    if not changed:
        return False
    p = Path(path)
    backup_dir.mkdir(parents=True, exist_ok=True)
    bak = backup_dir / p.name
    if not bak.exists():
        shutil.copy2(p, bak)
    tmp = p.with_suffix('.tmp.parquet')
    pq.write_table(pa.Table.from_pandas(out, preserve_index=False), tmp)
    os.replace(tmp, p)
    return True


def main() -> int:
    ap = argparse.ArgumentParser(description='字段统一 registry（读 config/data_schema.yaml）')
    ap.add_argument('--list', action='store_true', help='列出 schema 与路径绑定')
    ap.add_argument('--validate', action='store_true', help='校验已登记载体')
    ap.add_argument('--fix', action='store_true', help='把不符合 schema 的载体改齐')
    ap.add_argument('--apply', action='store_true', help='--fix 时真正写盘')
    ap.add_argument('--drop-bad-code', action='store_true',
                    help='--fix 时额外删除 code 不符合规范的行（如混入的 .THS 指数码）')
    ap.add_argument('--glob', default='', help='只处理匹配该 glob 的文件')
    ap.add_argument('--backup-dir', default='')
    args = ap.parse_args()

    spec = load_schema()
    print(f'规范文件 {SCHEMA_FILE}（version={spec.get("version")}，'
          f'{len(spec.get("schemas") or {})} 个 schema，{len(spec.get("paths") or [])} 条绑定）')

    if args.list or not (args.validate or args.fix):
        for sid, sch in (spec.get('schemas') or {}).items():
            print(f'  [{sid}] {sch.get("desc", "")[:60]}')
            print(f'        columns={sch.get("columns")}')
        print('  路径绑定：')
        for ent in spec.get('paths') or []:
            print(f'    {ent["glob"]}  →  {ent["schema"]}')

    pats = [args.glob] if args.glob else [e['glob'] for e in (spec.get('paths') or [])]
    files = []
    for g in pats:
        files += sorted(glob.glob(str(BASE / g)))
    if args.validate or args.fix:
        print(f'\n待处理 {len(files)} 个文件')
    bdir = Path(args.backup_dir) if args.backup_dir else (BASE / 'backups' / 'schema_fix_20261005')
    nbad = nfix = 0
    for f in files:
        sid, bad = validate_file(f, spec)
        if args.validate:
            if bad:
                nbad += 1
                print(f'  ✗ {f.replace(str(BASE) + os.sep, "")}  [{sid}]')
                for b in bad[:4]:
                    print(f'      - {b}')
        if args.fix:
            # ★注意：不能只看 `bad`（违规）。像「少两个可选列」这种 schema 漂移**不产生违规**，
            #   但必须改齐（否则同族文件列集合不一致）。一律交给 fix_file 自己判断有无变化。
            if not args.apply:
                sid2, sch2 = resolve_schema(f, spec)
                if sch2 is None or sch2.get('no_fix'):
                    continue
                import pandas as _pd
                _df = pq.read_table(f).to_pandas()
                _out = standardize(_df, sch2, spec)
                if list(_out.columns) == list(_df.columns) and not (bad):
                    continue
                print(f'  [待改] {f.replace(str(BASE) + os.sep, "")}: '
                      f'{"违规 " + str(bad[:2]) if bad else "schema 漂移"}')
                nfix += 1
                continue
            if fix_file(f, spec, bdir, drop_bad_code=args.drop_bad_code):
                nfix += 1
                print(f'  [已改] {f.replace(str(BASE) + os.sep, "")}')
    if args.validate:
        print(f'\n违规文件 {nbad}/{len(files)}')
    if args.fix:
        print(f'\n{"已修复" if args.apply else "待修复"} {nfix} 个文件'
              + (f'；备份在 {bdir}' if args.apply else '（加 --apply 执行）'))
    return 0


if __name__ == '__main__':
    sys.exit(main())
