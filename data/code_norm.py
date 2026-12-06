# -*- coding: utf-8 -*-
r"""data/code_norm.py — 行情源 symbol 拼装的**单一事实来源**（★2026-10-09 用户报障修复）。

## 为什么需要它

用户报障（原话）：「部分表格中存在前缀+六位代码的情况，比如 `sz920061`，导致数据无法下载，
程序运行不准确」。排查结论：**全仓有 12 处各自实现的 `sh`/`sz` 前缀工厂，判据互不一致**，
实测已确认的缺陷（每条都有实测证据）：

| 位置 | 缺陷 | 实测后果 |
| --- | --- | --- |
| `factors/opportunities/auction_sina_backfill.py::_sina_symbol` | 只有 sh/sz 两分支 | `920061` → **`sz920061`**（用户报障原文）；`sz920061` 输入 → `ssz920061` |
| `data/sync_astock_data.py::_tx_pre` | 先判 `6/9/5` 为沪 | `920061` → `sh920061`（腾讯只认 `bj920061`，实测 sz/sh 前缀**无任何返回**） |
| `data/sync_astock_data.py::_em_secid` | 同一判据 | 东财 `1.920061` ⇒ **空**（实测 `0.920061` = 西磁科技） |
| `data/tdx_source.py::market_of` | `c[0] in ("5","6","9")` → 沪 | 920xxx 判成沪市；`_tdxapi_index_code` 漏 920 |
| `_c6` / `to_source_symbol` / `kline` 的 `str(code).split('.')[0]` | 只按 `.` 切 | 已带前缀的输入原样带出 ⇒ `szsz920061` 类垃圾请求 |

## 设计

* **形态与市场全部由配置派生**：`data.schema_registry.normalize_code()`
  （驱动自 `config/data_schema.yaml::code_policy`）负责「任意写法 → 后缀式 `920061.BJ`」；
  本模块只做「后缀式 → 各源 symbol」的机械映射，映射表同样来自该配置
  （`em_market_by_suffix` / `tdx_market_by_suffix`），代码里**不硬编码号段**。
* **对脏输入宽容**：接受裸码 / 前缀式 / 后缀式 / 后缀别名 / 带空白，取不到 6 位数字时返回 `''`
  （调用方自行决定跳过还是报错），绝不产出 `szsz920061` 这类拼接垃圾。

## 用法

    from data.code_norm import to_sina, to_em_secid, to_suffix
    to_suffix('sz920061')     # '920061.BJ'
    to_sina('920061')         # 'bj920061'
    to_tencent('SH600519')    # 'sh600519'
    to_em_secid('920061')     # '0.920061'   （东财：沪=1，深/北=0）
    to_tdx_market('920061')   # 0
    to_baostock('600519')     # 'sh.600519'
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from data.schema_registry import load_schema, normalize_code  # noqa: E402

DIGITS_RE = re.compile(r'(\d{6})')
_FORM_RE = re.compile(r'^(\d{6})(?:\.(SH|SZ|BJ))?$')     # 归一后的形态：裸码 或 后缀式
_PRE_FORM_RE = re.compile(r'^(?:SH|SZ|BJ)\.?(\d{6})$')   # 兜底：仍是前缀式（配置缺 suffix 表时）
_SRC = {'SH': 'sh', 'SZ': 'sz', 'BJ': 'bj'}
_EM_DEFAULT = {'SH': 1, 'SZ': 0, 'BJ': 0}
_TDX_DEFAULT = {'SH': 1, 'SZ': 0, 'BJ': 0}
_POLICY: dict = {}

__all__ = ["policy", "to_suffix", "digits", "exchange", "to_sina", "to_tencent",
           "to_em_secid", "to_tdx_market", "to_baostock", "to_tdx_symbol"]


def _parts(code):
    """→ `(digits, suffix)`；**严格锚定**：不锚定的 `re.search(r'\\d{6}')` 会把
    `1A0001.THS`（同花顺内部指数码）误读成 `000001`，这是全仓已被警告过的坑。"""
    s = str(to_suffix(code) or '').strip().upper()
    m = _FORM_RE.match(s)
    if m:
        return m.group(1), (m.group(2) or '')
    m = _PRE_FORM_RE.match(s)
    if m:
        return m.group(1), ''
    return '', ''


def policy(refresh: bool = False) -> dict:
    """`config/data_schema.yaml::code_policy`（进程内缓存；缺配置时用规范默认兜底）。"""
    if refresh or not _POLICY:
        try:
            spec = load_schema() or {}
        except Exception:
            spec = {}
        _POLICY.clear()
        _POLICY.update(spec.get('code_policy') or {})
        _POLICY.setdefault('suffix_by_prefix', {'4': 'BJ', '8': 'BJ', '92': 'BJ', '6': 'SH',
                                                '5': 'SH', '9': 'SH', '0': 'SZ', '3': 'SZ',
                                                '1': 'SZ', '2': 'SZ'})
        _POLICY.setdefault('unambiguous_prefix', {'92': 'BJ'})
        _POLICY.setdefault('em_market_by_suffix', _EM_DEFAULT)
        _POLICY.setdefault('tdx_market_by_suffix', _TDX_DEFAULT)
    return _POLICY


def to_suffix(code) -> str:
    """任意写法 → 本仓标准后缀式（`920061.BJ` / `600519.SH`）；无法识别时原样返回（不抛）。"""
    return normalize_code(code, policy())


def digits(code) -> str:
    """取 6 位数字（`sz920061` / `SH.600519` / `600519.SH` / `600519` 都能取到）；取不到返回 `''`。

    ★严格锚定：`'foo600519bar'` / `'1A0001.THS'` 一律返回 `''`（不做「捞 6 位数字」）。
    """
    return _parts(code)[0]


def exchange(code) -> str:
    """返回 `SH` / `SZ` / `BJ`；无法识别返回 `''`。"""
    d, suf = _parts(code)
    if suf:
        return suf
    if not d:
        return ''
    pref = policy().get('suffix_by_prefix') or {}
    for k in sorted((str(x) for x in pref), key=len, reverse=True):
        if d.startswith(k):
            return str(pref[k]).upper()
    return ''


def _src(code) -> str:
    """小写源前缀：`sh` / `sz` / `bj`；无法识别返回 `''`。"""
    return _SRC.get(exchange(code), '')


def to_sina(code) -> str:
    """新浪 `hq.sinajs.cn` / `stock_zh_a_minute` symbol：`bj920061`、`sh600519`、`sz000001`。"""
    d = digits(code)
    p = _src(code)
    return p + d if (p and d) else ''


def to_tencent(code) -> str:
    """腾讯 `qt.gtimg.cn/q=` / `ifzq.gtimg.cn` symbol：与新浪同形（`bj920061`）。

    ★实测：腾讯行情**只认 `bj` 前缀**（`bj920061` 有数据，`sz920061` / `sh920061` 均无返回）；
      但腾讯 `mkline` **不支持北交所**（三种前缀皆 0 根）⇒ 调用方需对 `BJ` 单独判源不可用。
    """
    return to_sina(code)


def to_em_secid(code) -> str:
    """东财 push2 `secid`：`1.600519`（沪）/ `0.000001`（深）/ `0.920061`（北）。

    ★2026-10-09 实测：`0.920061` = 西磁科技；`1.920061` = 空 ⇒ 判定 920xxx 为沪是错的。
    """
    d = digits(code)
    ex = exchange(code)
    if not (d and ex):
        return ''
    mk = (policy().get('em_market_by_suffix') or _EM_DEFAULT).get(ex, 0)
    return f'{int(mk)}.{d}'


def to_tdx_market(code) -> int:
    """通达信/mootdx 市场号（`1`=沪，`0`=深/北，由 `tdx_market_by_suffix` 驱动）。"""
    ex = exchange(code)
    return int((policy().get('tdx_market_by_suffix') or _TDX_DEFAULT).get(ex, 0))


def to_tdx_symbol(code) -> str:
    """mootdx `bars(symbol=...)` 用的裸 6 位（市场由 `to_tdx_market` 单独给）。"""
    return digits(code)


def to_baostock(code) -> str:
    """baostock 口径：`sh.600519` / `sz.000001`（北交所在 baostock 无对应，返回空）。"""
    d = digits(code)
    p = _src(code)
    return f'{p}.{d}' if (p and d and p != 'bj') else ''
