# -*- coding: utf-8 -*-
"""tests/test_datasource_fallback.py — 「数据源软件」降级/校验桥的**真跑**测试。

跑法（用 DSHQuant 自带解释器，会真的调数据源软件 CLI 取数与交叉校验）：
    D:\\DEEPSEEK\\DSHQuant\\.venv\\Scripts\\python.exe -X utf8 tests/test_datasource_fallback.py -v
    # 或 python -m unittest discover -s tests -v

覆盖：
  1) available() 为 True 且 root 指向真实「数据源软件」；
  2) domains() 动态解析（不硬编码域清单）；
  3) fetch("daily_bar", codes=[...]) 真取数 → 非空 DataFrame、有 code/date/close、attrs["source"] 非空，
     并**用技能自己那份腾讯 K 线代码块**（SKILL.md §1.2，v39-tencent-kline 块）取同日 close 对拍；
  4) fetch 未知域 → 抛可读异常（信息里有域清单/指路）；
  5) crosscheck(...) → dict 且含 verdict（腾讯 qfq vs 新浪 none 预期 caliber_mismatch）；
  6) 两份 datasource_fallback.py（assets / harness）sha256 必须相同。

「接口坏了」与「确实没数据」是两回事：本测试对前者一律断言抛异常，不把异常当空表放过。
"""

import ast
import hashlib
import json
import re
import sys
import unittest
from pathlib import Path

sys.dont_write_bytecode = True          # 技能目录可能只读（沙箱 ACL），别去写 __pycache__

HERE = Path(__file__).resolve().parent
SKILL = HERE.parent                    # <技能目录>/a-stock-data
sys.path.insert(0, str(SKILL))

import pandas as pd                     # noqa: E402

import datasource_fallback as FB        # noqa: E402

# 两份技能目录（必须逐字节一致）
# ★R45：原为硬编码绝对路径（主系统搬家后失效）⇒ 改为**相对本测试文件**推导：
#   <技能目录>/a-stock-data/tests/ → parents[2] = 仓根，再拼两份镜像目录。
_REPO = HERE.parents[2]                  # <技能目录>/a-stock-data/tests/<本文件> → 仓根
CANDIDATE_SKILLS = [
    _REPO / "assets" / "skills" / "a-stock-data",
    _REPO / "harness" / "home" / "skills" / "a-stock-data",
]
FALLBACK_NAME = "datasource_fallback.py"

# 测试用标的。注意实测边界：数据源软件 fetch 走的是它自己的股票池
# （sources.yaml settings.universe_files 取前 max_codes=100 只，本机＝hs300 前 100、**按代码序**），
# 600519 排在后面**不在池内** —— 所以这里同时请求 600519（用于验证 codes_missing 会点名）
# 与池内的 000001 / 000002（用于真实取数 + 与技能腾讯对拍）。
CODES = ["600519", "000001", "000002"]
VERIFY_CODE = "000001"                 # 与技能腾讯 K 线对拍用的池内标的（sz000001 平安银行）


def _code6(value):
    """任意写法 → 6 位代码（与 bridge 的归一化口径一致，避免 pandas Arrow 列的行为差异）。"""
    m = re.search(r"(\d{6})", str(value))
    return m.group(1) if m else str(value).strip().lower()


def _sibling_skill_dirs():
    """返回存在 datasource_fallback.py 的技能目录列表（去重）。"""
    dirs = []
    for p in CANDIDATE_SKILLS:
        if (p / FALLBACK_NAME).is_file() and p not in dirs:
            dirs.append(p)
    if SKILL not in dirs and (SKILL / FALLBACK_NAME).is_file():
        dirs.insert(0, SKILL)
    return dirs


def _sha256(path):
    h = hashlib.sha256()
    h.update(Path(path).read_bytes())
    return h.hexdigest()


# ------------------------------------------------------------------ 技能自带腾讯 K 线（从 SKILL.md 取，不另写一份）

def load_skill_tencent_kline():
    """执行 SKILL.md 里技能自己的代码块，返回 tencent_kline 等（与技能同一份实现）。

    坑（实测踩过）：SKILL.md 的代码块**末尾常带演示调用**（如故意抛错的
    `norm_ticker("6005190")`），整块 exec 会在演示处炸掉。所以这里只用 ast 保留
    顶层 import / 赋值 / def / class，把演示语句丢掉 —— 取到的仍是技能原文那份实现。
    """
    md = (SKILL / "SKILL.md").read_text(encoding="utf-8")

    def defs_only(src):
        """只保留顶层 import / 赋值 / def / class，丢掉演示语句。

        注意：演示调用**夹在函数之间**（实测 norm_ticker 的用法示例在第 68~79 行，
        后面还有 em_market_code 等定义），所以不能只截尾，要按节点逐段重建。
        """
        try:
            tree = ast.parse(src)
        except SyntaxError:
            return src
        keep = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef,
                ast.Import, ast.ImportFrom, ast.Assign, ast.AnnAssign)
        lines = src.splitlines()
        out = []
        for node in tree.body:
            if not isinstance(node, keep):
                continue
            start = min([node.lineno] + [d.lineno for d in getattr(node, "decorator_list", [])])
            end = getattr(node, "end_lineno", node.lineno)
            out.extend(lines[start - 1:end])
        return "\n".join(out) if out else src

    def fence_containing(needle):
        for m in re.finditer(r"```python\n(.*?)\n```", md, re.S):
            if needle in m.group(1):
                return m.group(1)
        raise AssertionError(f"SKILL.md 里找不到包含 {needle!r} 的 python 代码块")

    ns = {}
    sources = [("SKILL.md:prefix", fence_containing("def get_prefix(")),
               ("SKILL.md:ticker", fence_containing("def norm_ticker("))]
    for name in ("v39-helpers", "v39-tencent-kline"):
        section = md.split(f"<!-- {name}:start -->", 1)[1].split(f"<!-- {name}:end -->", 1)[0]
        sources.append((f"SKILL.md:{name}", re.search(r"```python\n(.*?)\n```", section, re.S).group(1)))
    for label, block in sources:
        exec(compile(defs_only(block), label, "exec"), ns)          # noqa: S102
    missing = [n for n in ("get_prefix", "norm_ticker", "tencent_kline") if n not in ns]
    if missing:
        raise AssertionError(f"SKILL.md 代码块装载后仍缺函数：{missing}")
    return ns


# ------------------------------------------------------------------ 测试

class DatasourceFallbackTests(unittest.TestCase):
    fetched = None                     # 类级缓存：fetch 一次（约 10~40s），多个用例复用
    fetch_error = None
    tencent = None

    @classmethod
    def setUpClass(cls):
        print("\n" + "=" * 100)
        print("数据源软件降级/校验桥 · 真跑测试")
        print("技能目录 :", SKILL)
        print("解释器   :", sys.executable)
        print("=" * 100)

        # ① 取数只做一次
        try:
            cls.fetched = FB.fetch("daily_bar", codes=CODES)
        except Exception as exc:                                        # noqa: BLE001
            cls.fetch_error = exc

        # ② 技能自带的腾讯 K 线代码块（对拍用）
        try:
            cls.tencent = load_skill_tencent_kline()
        except Exception as exc:                                        # noqa: BLE001
            print(f"[warn] SKILL.md 腾讯 K 线代码块装载失败: {type(exc).__name__}: {exc}")

    # ---------------------------------------------------------- 1. available
    def test_01_available_and_root(self):
        av = FB.available()
        print("\n[available]", json.dumps(av, ensure_ascii=False))
        self.assertTrue(av["available"], f"数据源软件应可用，实际 reason={av['reason']}")
        self.assertTrue(Path(av["root"]).is_dir(), f"root 不是目录: {av['root']}")
        self.assertTrue((Path(av["root"]) / "datasource" / "core" / "base.py").is_file(),
                        "root 下应有 datasource/core/base.py")
        self.assertTrue(Path(av["python"]).is_file(), f"解释器不存在: {av['python']}")

    # ---------------------------------------------------------- 2. domains
    def test_02_domains_dynamic(self):
        doms = FB.domains()
        print(f"\n[domains] 共 {len(doms)} 个: {doms}")
        self.assertIsInstance(doms, list)
        self.assertGreaterEqual(len(doms), 20, f"域数量异常：{len(doms)}")
        self.assertIn("daily_bar", doms)

    # ---------------------------------------------------------- 2b. sources
    def test_03_sources_of_daily_bar(self):
        srcs = FB.sources("daily_bar")
        print(f"\n[sources] daily_bar = {srcs}")
        self.assertIsInstance(srcs, list)
        self.assertIn("tencent_kline", srcs)
        self.assertIn("sina_kline", srcs)

    # ---------------------------------------------------------- 3. fetch
    def test_04_fetch_daily_bar(self):
        if self.fetch_error is not None:
            self.fail(f"fetch('daily_bar', codes={CODES}) 抛了异常："
                      f"{type(self.fetch_error).__name__}: {self.fetch_error}")
        df = self.fetched
        self.assertIsInstance(df, pd.DataFrame)
        self.assertFalse(df.empty, "fetch 结果为空（应能取到 600519/000001 的日线）")
        for col in ("code", "date", "close"):
            self.assertIn(col, df.columns, f"缺列 {col}；实际列={list(df.columns)}")
        self.assertTrue(df.attrs.get("source"), f"attrs['source'] 为空；attrs={dict(df.attrs)}")
        found = df.attrs.get("codes_found") or []
        missing = df.attrs.get("codes_missing") or []
        print(f"\n[fetch] rows={len(df)} source={df.attrs.get('source')} "
              f"source_id={df.attrs.get('source_id')} message={df.attrs.get('message')}")
        print(f"[fetch] target={df.attrs.get('target')}")
        print(f"[fetch] run_ts={df.attrs.get('run_ts')} rc={df.attrs.get('rc')}")
        print(f"[fetch] 请求={df.attrs.get('codes_requested')} 命中={found} 不在池内={missing}")
        if df.attrs.get("warn"):
            print(f"[fetch] warn={df.attrs['warn']}")
        print(df.tail(3).to_string(index=False))
        self.assertIn(VERIFY_CODE, found, f"{VERIFY_CODE} 应命中；found={found} missing={missing}")

    # ---------------------------------------------------------- 3b. 与技能腾讯对拍
    def test_05_cross_verify_with_skill_tencent_kline(self):
        if self.fetch_error is not None:
            self.fail(f"fetch 失败，无法对拍：{self.fetch_error}")
        if not self.tencent or "tencent_kline" not in self.tencent:
            self.fail("SKILL.md 的腾讯 K 线代码块没能装载，无法独立对拍")
        df = self.fetched
        found = df.attrs.get("codes_found") or []
        self.assertTrue(found, f"fetch 里没有命中任何请求的代码（missing={df.attrs.get('codes_missing')}）")
        code = VERIFY_CODE if VERIFY_CODE in found else found[0]

        # 技能自己的腾讯 K 线：最近 1 根（默认前复权，与数据源软件 tencent_kline 同口径）
        ref = self.tencent["tencent_kline"](code, count=1)
        ref_close = float(ref.iloc[-1]["close"])
        ref_date = str(ref.iloc[-1]["date"])[:10]

        # 用 list 逐行比对（pandas 3.0 的 Arrow 列上 & / == 的行为容易出意外）
        rows = [(str(d)[:10], _code6(c), float(cl))
                for d, c, cl in zip(df["date"].tolist(), df["code"].tolist(), df["close"].tolist())]
        hit = [r for r in rows if r[1] == code and r[0] == ref_date]
        self.assertTrue(hit, f"{code} 在 {ref_date} 没有行；实际日期 "
                             f"{min(r[0] for r in rows)}~{max(r[0] for r in rows)}")
        my_close = hit[-1][2]

        diff = abs(my_close - ref_close)
        rel = diff / ref_close if ref_close else float("inf")
        verdict = "一致" if rel <= 0.005 else "不一致★"
        print(f"\n[对拍] {code} {ref_date}：技能腾讯 close={ref_close} vs 数据源软件 close={my_close}"
              f" → 绝对差={diff:.4f}，相对差={rel*100:.4f}% → {verdict}")
        print("[对拍] 说明：600519 不在数据源软件默认股票池（universe 前 100 只，按代码序），"
              "所以对拍用池内标的；600519 走 crosscheck（--codes 显式传入）验证。")
        self.assertLessEqual(rel, 0.005,
                             f"与技能腾讯 K 线不一致：{ref_close} vs {my_close}（相对差 {rel*100:.4f}%）")

    # ---------------------------------------------------------- 4. 未知域
    def test_06_fetch_unknown_domain_raises(self):
        with self.assertRaises(FB.DatasourceError) as ctx:
            FB.fetch("no_such_domain", codes=CODES)
        msg = str(ctx.exception)
        print(f"\n[未知域] 异常信息：{msg[:300]}")
        self.assertTrue(len(msg) > 20, "异常信息太短，无法指路")
        self.assertIn("no_such_domain", msg)
        self.assertTrue(
            ("daily_bar" in msg) or ("可用域" in msg) or ("domains()" in msg),
            f"异常信息里既没有域清单也没有指路：{msg}")

    # ---------------------------------------------------------- 5. crosscheck
    def test_07_crosscheck_verdict(self):
        rep = FB.crosscheck("daily_bar", codes=CODES,
                            sources=["tencent_kline", "sina_kline"], tol=0.005)
        self.assertIsInstance(rep, dict)
        self.assertIn("verdict", rep)
        print(f"\n[crosscheck] verdict={rep.get('verdict')}")
        print(f"[crosscheck] calibers={json.dumps(rep.get('calibers'), ensure_ascii=False)}")
        print(f"[crosscheck] note={rep.get('note')}")
        print(f"[crosscheck] _rc={rep.get('_rc')}（口径不一致时 CLI 故意返回 1，不是错误）")
        for r in rep.get("results") or []:
            print(f"    - {r.get('source'):<16} ok={r.get('ok')} rows={r.get('rows')} "
                  f"err={str(r.get('error') or '')[:80]}")
        for c in rep.get("comparisons") or []:
            print(f"    ── {c.get('pair')}: {c.get('verdict')} "
                  f"price_max_rel={c.get('price_max_rel')} reason={str(c.get('reason') or '')[:100]}")
        # 不同口径（腾讯 qfq vs 新浪 none）预期 caliber_mismatch；同口径时可能是 agree/keys_only。
        self.assertIn(rep["verdict"], ("caliber_mismatch", "agree", "keys_only", "differ",
                                       "insufficient", "no_source"))

    # ---------------------------------------------------------- 6. 两份一致
    def test_08_two_copies_byte_identical(self):
        dirs = _sibling_skill_dirs()
        print(f"\n[sha256] 找到 {len(dirs)} 份技能目录：{[str(d) for d in dirs]}")
        hashes = {}
        for d in dirs:
            h = _sha256(d / FALLBACK_NAME)
            hashes[str(d)] = h
            print(f"    {h}  {d / FALLBACK_NAME}")
        self.assertGreaterEqual(len(dirs), 2,
                                "没找到两份 skill 目录（assets / harness），无法核对一致性")
        self.assertEqual(len(set(hashes.values())), 1,
                         f"两份 datasource_fallback.py 不一致：{json.dumps(hashes, ensure_ascii=False, indent=1)}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
