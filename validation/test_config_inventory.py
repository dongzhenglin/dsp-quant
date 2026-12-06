# -*- coding: utf-8 -*-
r"""validation/test_config_inventory.py — 配置清单可发现性（R261 建）。

背景：R260 实测 config/ 有 21 份 *.yaml 但**没有 README**、docs/README.md 也 0 处提及，
  ⇒ 新建了 config/README.md。本守卫把"配置可发现性"钉成断言。

判据：B1 config/ 下有 *.yaml（非空）；B2 每份 .yaml 要么有配套 .example、要么前 5 行内含 # 注释；B3 config/README.md 存在。
★A0 组为纯函数反证（不依赖配置目录内容）。
r"""
import re
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
CFG = BASE / "config"
HASH = chr(35) + " 说明"
PLAIN = "key-value-only"
PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def has_doc(has_example, head_text):
    r"""纯函数：配置是否可发现（有 .example，或前 5 行含 # 注释）。"""
    try:
        if bool(has_example):
            return True
        for line in str(head_text).splitlines()[:5]:
            if line.strip().startswith("#"):
                return True
        return False
    except Exception:
        return False


def same_set(a, b):
    r"""纯函数：两个名字集合是否完全相等（★逐份表新鲜度的判据）。"""
    try:
        return set(a) == set(b)
    except Exception:
        return False


def main():
    print("== A0 组：判据自检（★不依赖配置目录内容）==")
    check("A0.1 反证：有 .example 必须判是", has_doc(True, "") is True)
    check("A0.2 反证：无 example 但首行是注释 ⇒ 判是", has_doc(False, HASH) is True)
    check("A0.3 反证：既无 example 也无注释 ⇒ 判否", has_doc(False, PLAIN) is False)
    check("A0.4 反证：名字集合相等必须判是", same_set(["a", "b"], ["b", "a"]) is True)
    check("A0.5 反证：少一个必须判否", same_set(["a"], ["a", "b"]) is False)
    check("A0.6 反证：多一个必须判否", same_set(["a", "b", "c"], ["a", "b"]) is False)

    print("== B 组：配置清单 ==")
    if not CFG.is_dir():
        print("  !! config/ 不存在 ⇒ 仅 A0 有效（★跳过不等于验证）")
        print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
        return 1 if FAILS else 0
    yamls = sorted(CFG.glob("*.yaml"))
    check("B1 config/ 下有 *.yaml", len(yamls) > 0, "%d 份" % len(yamls))
    bad = []
    for p in yamls:
        ex = p.with_suffix(p.suffix + ".example")
        if not ex.exists():
            ex = CFG / (p.stem + ".example")
        try:
            head = "".join(p.read_text(encoding="utf-8", errors="ignore").splitlines(True)[:5])
        except Exception:
            head = ""
        if not has_doc(ex.exists(), head):
            bad.append(p.name)
    check("B2 每份 .yaml 都有配套 .example 或前 5 行注释（★可发现）", not bad,
          ("缺说明 %d 份：%s" % (len(bad), bad[:6])) if bad else "")
    check("B3 config/README.md 存在（总说明）", (CFG / "README.md").exists())
    # ★R264：逐份表新鲜度 —— 表里列的配置集合必须 == 实际 *.yaml 集合
    rm = CFG / "README.md"
    listed, actual = [], [p.name for p in yamls]
    if rm.exists():
        try:
            _txt = rm.read_text(encoding="utf-8", errors="ignore")
            _i = _txt.find("## 五、")
            if _i > 0:
                _txt = _txt[_i:]
            for line in _txt.splitlines():
                m = re.match(r"^\|\s*`([A-Za-z0-9_.-]+\.yaml)`\s*\|", line)
                if m:
                    listed.append(m.group(1))
        except Exception:
            pass
    check("B4 逐份表（config/README.md）与实际 *.yaml 完全一致（★新鲜度）",
          same_set(listed, actual),
          ("表 %d / 实际 %d ｜ 表缺=%s 表多=%s" % (len(listed), len(actual),
            sorted(set(actual) - set(listed))[:4], sorted(set(listed) - set(actual))[:4])))

    print()
    print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
    for f in FAILS:
        print("  - " + f)
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())