# -*- coding: utf-8 -*-
"""
execution/codes.py — 股票代码口径收敛（分层声明，禁止手写切片）

为什么需要这个模块：DSHQuant 内部存在多种代码写法，混用会**静默查空**
（不报错、只是查不到数据），是量化系统里最贵的一类 bug。

本仓库的实测口径（2026-09-16 对 data/cache/bars.db 只读核查，2917 万行）：
- 个股   ：**后缀式**  ``600519.SH`` / ``000001.SZ`` / ``830799.BJ``
            实测 2461 SH + 3087 SZ + 343 BJ = 5891 个
- 指数   ：**前缀式**  ``SH.000001`` / ``SZ.399006``
            实测 15 个，与 config/params.yaml 的 index_codes 清单一一对应
            指数刻意用前缀式，是为了让既有 ``code NOT LIKE 'SH.%'`` 过滤
            能把指数行从个股聚合中排除
- 无裸码   ：实测 ``bare_like = 0``

⚠️ **已知歧义**：``000001`` 同时是深市平安银行(``000001.SZ``)与上证综指
(``SH.000001``)。裸 6 位一律按**个股**解析；要表达指数必须显式给前缀式。
（config/params.yaml 亦已就此告警）

铁律：**任何跨层传递代码，一律先过 normalize()；禁止在手写 SQL / 比较里手工切片。**
"""
from typing import Optional

import sys
# ★2026-09-25：本机控制台默认 GBK，直接 print emoji 会 UnicodeEncodeError（退出码 1）
#   → 统一强制 UTF-8（惯例同 scripts/install_tasks.py:26-30）；不删 emoji（它们写入 JSON/前端可见文案）。
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

#: 交易所前缀 -> 后缀
_PREFIX_TO_SUFFIX = {"SH": "SH", "SZ": "SZ", "BJ": "BJ"}
_VALID_EXCHANGES = ("SH", "SZ", "BJ")


class CodeFormatError(ValueError):
    """代码无法解析成合法口径。"""


def _digits(code: str) -> str:
    """取出其中的 6 位数字部分。"""
    return "".join(ch for ch in code if ch.isdigit())


def infer_exchange(digits: str) -> str:
    """由 6 位数字推断交易所。规则按 A 股代码段划分。

    SH：60/68(科创) 开头；5 开头为沪市基金/ETF
    SZ：00/30 开头；1 开头为深市基金/ETF
    BJ：4/8 开头，以及 920 段（北交所新代码段）
    """
    if len(digits) != 6 or not digits.isdigit():
        raise CodeFormatError("非法代码位数: %r" % digits)
    if digits.startswith(("60", "68", "90")) or digits.startswith("5"):
        return "SH"
    if digits.startswith(("00", "30", "20")) or digits.startswith("1"):
        return "SZ"
    if digits.startswith(("4", "8")) or digits.startswith("920"):
        return "BJ"
    # 兜底：6 开头归沪、其余归深（保持确定性，不抛错，避免上游崩溃）
    return "SH" if digits.startswith("6") else "SZ"


#: 指数判定表：(交易所, 数字段前缀) -> 是否指数
#: 必须**交易所 + 数字段共同决定**，只看数字段会误判——
#: `000001.SZ` 是深市平安银行（个股），`SH.000001` 才是上证综指；
#: 两者数字段都是 000001，仅靠数字段无法区分。
_INDEX_RULES = (
    ("SH", "000"),      # 上证系列指数
    ("SZ", "399"),      # 深证系列指数
    ("BJ", "899"),      # 北证系列指数
)


def _looks_like_index(exchange: str, digits: str) -> bool:
    """指数判定 = 交易所 + 数字段共同决定（与 params.yaml 的 15 条对齐）。"""
    if len(digits) != 6:
        return False
    return any(exchange == ex and digits.startswith(pfx) for ex, pfx in _INDEX_RULES)


def split(code: str) -> tuple:
    """拆成 (交易所, 6位数字, 是否指数)。

    判定规则（本模块核心，写错即静默查空）：
    1. **是否指数由「交易所 + 数字段」共同决定**（见 _INDEX_RULES）：
       ``SH.000300``/``SZ.399006``/``BJ.899050`` 是指数，归一为前缀式；
       ``000001.SZ``（平安银行）数字段同为 000 但交易所是 SZ，**属个股**。
    2. 裸 6 位（``000001``）一律按个股 → ``000001.SZ``；
       上证综指必须显式写 ``SH.000001``（params.yaml 亦有此告警）。
    3. 个股一律归一为**后缀式**（bars.db 个股行口径）。

    反例（都会被本模块正确区分）：
       ``SH600519`` → 600519.SH（个股；曾被误判为指数产出 SH.600519）
       ``000001.SZ`` → 000001.SZ（个股；曾被误判为指数产出 SZ.000001）
    """
    if code is None:
        raise CodeFormatError("代码为空")
    raw = str(code).strip().upper()
    if not raw:
        raise CodeFormatError("代码为空")

    # 显式交易所标记（前缀式，带点或不带点）
    for ex in _VALID_EXCHANGES:
        if raw.startswith(ex + "."):
            digits = _digits(raw[len(ex) + 1:])
            if len(digits) != 6:
                raise CodeFormatError("无法识别的代码格式: %r" % code)
            return ex, digits, _looks_like_index(ex, digits)
        if raw.startswith(ex) and raw[len(ex):].isdigit() and "." not in raw:
            digits = _digits(raw[len(ex):])
            if len(digits) != 6:
                raise CodeFormatError("无法识别的代码格式: %r" % code)
            return ex, digits, _looks_like_index(ex, digits)

    # 后缀式：600519.SH
    if "." in raw:
        left, _, right = raw.partition(".")
        if right in _VALID_EXCHANGES and left.isdigit():
            return right, left, _looks_like_index(right, left)
        raise CodeFormatError("无法识别的代码格式: %r" % code)

    # 裸 6 位：一律按个股（歧义已在 docstring 声明）
    digits = _digits(raw)
    if len(digits) != 6:
        raise CodeFormatError("无法识别的代码格式: %r" % code)
    ex = infer_exchange(digits)
    return ex, digits, _looks_like_index(ex, digits)


def normalize(code: str) -> str:
    """归一到 DSHQuant 个股口径（后缀式）。指数请用 to_prefix()。"""
    ex, digits, is_index = split(code)
    if is_index:
        return to_prefix(code)
    return "%s.%s" % (digits, ex)


def to_suffix(code: str) -> str:
    """转为后缀式 ``600519.SH``（个股口径，与 bars.db 个股行一致）。"""
    ex, digits, _ = split(code)
    return "%s.%s" % (digits, ex)


def to_prefix(code: str) -> str:
    """转为前缀式 ``SH.600519``（bars.db 指数行口径）。"""
    ex, digits, _ = split(code)
    return "%s.%s" % (ex, digits)


def is_index_like(code: str) -> bool:
    """是否为 bars.db 里的指数行（前缀式）。"""
    try:
        return split(code)[2]
    except CodeFormatError:
        return False


def digits_of(code: str) -> str:
    """取 6 位数字（用于与 stock_basic 等裸码表对齐）。"""
    return split(code)[1]


def exchange_of(code: str) -> str:
    return split(code)[0]


def with_exchange(code: str, exchange: str) -> str:
    """强制指定交易所后输出后缀式（用于修正推断错误）。"""
    ex = str(exchange).strip().upper()
    if ex not in _VALID_EXCHANGES:
        raise CodeFormatError("非法交易所: %r" % exchange)
    return "%s.%s" % (digits_of(code), ex)


def is_valid(code: Optional[str]) -> bool:
    """宽松校验：能解析即合法。用于入参兜底，不抛错。"""
    if not code:
        return False
    try:
        split(str(code))
        return True
    except CodeFormatError:
        return False


#: bars.db 读取代码时的统一 SQL 片段说明（供插件层复用，避免各写一份）
BARS_STOCK_FILTER = "code NOT LIKE 'SH.%' AND code NOT LIKE 'SZ.%' AND code NOT LIKE 'BJ.%'"


if __name__ == "__main__":
    cases = ["600519.SH", "600519", "SH600519", "SH.600519",
             "000001.SZ", "000001", "SH.000001", "sz399006", "830799.BJ"]
    print("=== 代码口径收敛自测 ===")
    print("%-12s %-8s %-12s %-12s %-8s" % ("输入", "交易所", "normalize", "to_prefix", "指数?"))
    for c in cases:
        try:
            print("%-12s %-8s %-12s %-12s %-8s" % (
                c, exchange_of(c), normalize(c), to_prefix(c), is_index_like(c)))
        except CodeFormatError as exc:
            print("%-12s ERROR %s" % (c, exc))

    # --- 个股：一律后缀式（与 bars.db 个股行一致）---
    assert normalize("600519") == "600519.SH"
    assert normalize("600519.SH") == "600519.SH"
    assert normalize("SH.600519") == "600519.SH", "SH.600519 是个股，应归一为后缀式"
    assert normalize("SH600519") == "600519.SH", "回归：SH600519 曾被误判为指数"
    assert normalize("000001") == "000001.SZ", "裸 000001 必须按深市个股解析"
    assert normalize("300750") == "300750.SZ"
    assert normalize("830799.BJ") == "830799.BJ"
    assert to_prefix("600519.SH") == "SH.600519"
    assert not is_index_like("600519.SH")
    assert not is_index_like("SH600519"), "回归：SH600519 不得判为指数"

    # --- 歧义对：同数字段、不同交易所，必须区分（回归实测踩到的静默查空）---
    assert normalize("000001.SZ") == "000001.SZ", \
        "回归：000001.SZ 是深市平安银行（个股），曾被误判为指数产出 SZ.000001 导致查空"
    assert not is_index_like("000001.SZ"), "回归：000001.SZ 不得判为指数"
    assert normalize("SH.000001") == "SH.000001", "上证综指应保持前缀式"
    assert is_index_like("SH.000001")
    assert normalize("000001") == "000001.SZ", "裸 000001 = 平安银行"
    print("歧义对区分     : PASS（000001.SZ 个股 / SH.000001 指数）")

    # --- 指数：与 config/params.yaml 的 15 条 index_codes 逐一对齐 ---
    index_map = {
        "sh000001": "SH.000001", "sz399001": "SZ.399001", "sh000300": "SH.000300",
        "sh000016": "SH.000016", "sh000905": "SH.000905", "sh000903": "SH.000903",
        "sz399005": "SZ.399005", "sz399006": "SZ.399006", "sz399330": "SZ.399330",
        "sz399673": "SZ.399673", "sh000852": "SH.000852", "sz399303": "SZ.399303",
        "sh000688": "SH.000688", "sh000510": "SH.000510", "bj899050": "BJ.899050",
    }
    for src, want in index_map.items():
        got = normalize(src)
        assert got == want, "指数口径不符: %s -> %s（应为 %s）" % (src, got, want)
        assert is_index_like(src), "%s 应判为指数" % src
    print("\n指数口径       : %d/%d 与 params.yaml index_codes 一致"
          % (len(index_map), len(index_map)))

    # --- 非法输入 ---
    assert not is_valid("") and not is_valid("ABC") and not is_valid("12345")
    print("非法输入拒绝   : PASS")
    print("\n自测 PASS ✅")
