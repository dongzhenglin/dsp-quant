# -*- coding: utf-8 -*-
"""Negative control: real lag must STILL be reported as stale."""
import io, sys, copy, json
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
sys.path.insert(0, r"D:\DEEPSEEK\数据源软件")

from datasource.core.registry import Registry
from datasource.core.state import freshness, read_state

reg = Registry()
base = read_state()


def probe(label, mutate, root=None, expect=None):
    st = copy.deepcopy(base)
    mutate(st)
    r = reg if root is None else _FakeReg(root)
    fr = {f["domain"]: f for f in freshness(r, st)}
    got = fr["auction"]["stale"]
    ok = "OK " if (expect is None or got == expect) else "FAIL"
    print("%-4s %-58s stale=%-6s (expect %s) age=%s newTD=%s latest_td=%s"
          % (ok, label, got, expect, fr["auction"]["age_days"],
             fr["auction"]["new_trading_day_since"], fr["auction"]["latest_trade_date"]))


class _FakeReg:
    def __init__(self, root):
        self.dshquant_root = root

    def domains(self):
        return reg.domains()


probe("长假中（真实状态：10-01 跑过，无新交易日）", lambda s: None, expect=False)
probe("真空转：last_success=2026-09-25，已出现 09-30 交易日",
      lambda s: s["domains"]["auction"].update({"last_success": "2026-09-25 10:00:00"}), expect=True)
probe("阈值内：last_success=2026-09-29（交易日 09-30 已过，age<1? 否）",
      lambda s: s["domains"]["auction"].update({"last_success": "2026-09-29 23:00:00"}), expect=True)
probe("刚跑过：last_success=2026-10-02",
      lambda s: s["domains"]["auction"].update({"last_success": "2026-10-02 23:00:00"}), expect=False)
probe("日历不可得（dshquant_root='') → 完全退回旧口径，真滞后仍报",
      lambda s: s["domains"]["auction"].update({"last_success": "2026-09-25 10:00:00"}),
      root="", expect=True)
probe("日历不可得 + 刚跑过 → 长假不飘红（旧口径会报）",
      lambda s: s["domains"]["auction"].update({"last_success": "2026-10-01 23:00:00"}),
      root="", expect=True)
probe("从未成功（last_success 空）→ stale=True（原语义保持）",
      lambda s: s["domains"]["auction"].update({"last_success": ""}), expect=True)
