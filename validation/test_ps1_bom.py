# -*- coding: utf-8 -*-
r"""validation/test_ps1_bom.py — PowerShell 脚本「编码 / 截断」回归守卫（★2026-11-17）

为什么有这一组
--------------
业主 2026-11-17 报障（截图）：`tools\lan_sync.ps1:45` 调用 `Substring` 抛
「索引和长度必须引用该字符串内的位置。参数名: length」。
现场查明两件事：

  ① **同一行既做 `-replace` 又做 `.Substring(`**：先把 `\r?\n` 压平成空格（串变短），
     再用**压平前**的长度当上限 ⇒ 越界。这是本仓第 3 次同类自伤（前两次在 `prune_temp`/旧
     `lan_sync`），靠人记不住。
  ② **UTF-8 BOM 被编辑器吃掉**：`tools/lan_sync.ps1` 文件头写明「★本文件必须 UTF-8 with BOM」，
     而 Windows PowerShell 5.1 读无 BOM 的 UTF-8 会按 ANSI(GBK) 解释，中文日志/注释变乱码。
     实测 `scripts\restart_harness_3080.ps1` 就是「有中文、无 BOM」——本轮一并补上。

断言
----
  A1 反证：合成「有非 ASCII、无 BOM」的临时 .ps1 必须被检出
  A2 反证：合成「有 BOM」的同一内容必须判绿
  A3 反证：合成「同一行 -replace + .Substring(」必须被检出
  B1 仓库内（排除 .venv/runtime/vendor/node_modules/backups/_tmp）所有**含非 ASCII** 的 .ps1 必须带 UTF-8 BOM
  B2 这些 .ps1 必须能被 UTF-8 严格解码
  C1 这些 .ps1 不得出现「同一行 `-replace` 与 `.Substring(`」的危险写法
  D1 普查非空（.ps1 数量 > 5，否则判据坏了）

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_ps1_bom.py
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
PASSES, FAILS = [], []
SKIP_DIRS = ("\\.venv\\", "\\runtime\\", "\\vendor\\", "\\node_modules", "\\backups\\",
             "\\_tmp\\", "\\.git\\", "\\_sh\\")

#: 危险写法：同一行先 -replace 再按「压平前」长度 Substring（2026-11-17 事故原型）
DANGER_TOKENS = ("-replace", ".Substring(")


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def _has_bom(b: bytes) -> bool:
    return len(b) >= 3 and b[:3] == b"\xef\xbb\xbf"


def _non_ascii(txt: str) -> bool:
    return any(ord(ch) > 127 for ch in txt)


def scan_one(path: Path) -> dict:
    """单文件体检 → {bom, utf8_ok, non_ascii, danger:[(lineno, text)]}"""
    raw = path.read_bytes()
    out = {"bom": _has_bom(raw), "utf8_ok": True, "non_ascii": False, "danger": []}
    try:
        txt = raw.decode("utf-8-sig")            # sig：有 BOM 也能解
    except UnicodeDecodeError:
        out["utf8_ok"] = False
        return out
    out["non_ascii"] = _non_ascii(txt)
    in_block = False
    for i, line in enumerate(txt.splitlines(), 1):
        s = line.strip()
        # 注释里**引用**事故原型是允许的（本仓大量「病史注释」）；只查真正会执行的代码行。
        if in_block:
            if "#>" in s:
                in_block = False
            continue
        if s.startswith("<#"):
            in_block = "#>" not in s
            continue
        if s.startswith("#"):
            continue
        if all(t in line for t in DANGER_TOKENS):
            out["danger"].append((i, s[:120]))
    return out


def scan_tree(root: Path) -> list:
    out = []
    for p in root.rglob("*.ps1"):
        s = str(p)
        if any(d in s for d in SKIP_DIRS):
            continue
        out.append(p)
    return sorted(out)


def main() -> int:
    print("== A 反证：判据本身有鉴别力 ==")
    with tempfile.TemporaryDirectory(prefix="ps1bom_") as td:
        d = Path(td)
        bad = d / "bad.ps1"
        bad.write_text("Write-Host '中文'\n", encoding="utf-8")          # 无 BOM
        good = d / "good.ps1"
        good.write_bytes(b"\xef\xbb\xbfWrite-Host '\xe4\xb8\xad\xe6\x96\x87'\n")
        danger = d / "danger.ps1"
        danger.write_text("$x = ($y -replace 'a', ' ').Substring(0, 9)\n", encoding="utf-8")
        r_bad, r_good, r_dan = scan_one(bad), scan_one(good), scan_one(danger)
        check("A1 无 BOM + 中文 → 必须判需 BOM", r_bad["non_ascii"] and not r_bad["bom"], r_bad)
        check("A2 同一内容带 BOM → 必须判绿", r_good["non_ascii"] and r_good["bom"], r_good)
        check("A3 同一行 -replace + .Substring( → 必须被检出", bool(r_dan["danger"]), r_dan["danger"])

    print("== B/C 真实脚本普查 ==")
    files = scan_tree(BASE)
    check("D1 普查非空（> 5 个 .ps1）", len(files) > 5, "n=%d" % len(files))
    no_bom, not_utf8, dang = [], [], []
    for p in files:
        r = scan_one(p)
        rel = str(p.relative_to(BASE))
        if not r["utf8_ok"]:
            not_utf8.append(rel)
            continue
        if r["non_ascii"] and not r["bom"]:
            no_bom.append(rel)
        for ln, txt in r["danger"]:
            dang.append("%s:%d" % (rel, ln))
    check("B1 含非 ASCII 的 .ps1 必须带 UTF-8 BOM", not no_bom, "缺 BOM=%s" % (no_bom[:6] or "无"))
    check("B2 所有 .ps1 必须可 UTF-8 解码", not not_utf8, "坏编码=%s" % (not_utf8[:6] or "无"))
    check("C1 不得出现「同一行 -replace + .Substring(」", not dang, "命中=%s" % (dang[:6] or "无"))
    print("  --  普查 %d 个 .ps1（排除 .venv/runtime/vendor/node_modules/backups/_tmp）" % len(files))

    print()
    print("=" * 64)
    print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
    for f in FAILS:
        print("   XX " + f)
    return 1 if FAILS else 0


if __name__ == "__main__":
    raise SystemExit(main())
