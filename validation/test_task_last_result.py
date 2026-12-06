# -*- coding: utf-8 -*-
r"""validation/test_task_last_result.py — ★R136/R142/R143/R145：计划任务结果码守卫（含**新鲜度**）

★R660 定位（与 `test_task_health` 分工，不要重复实现）：
  本组只做**码分类学** —— 「schtasks 的这些非零码，每一个是否都有解释」；
  「任务到底健康不健康」由 `test_task_health` 用**合并判据**（台账 ∪ schtasks，见 `data/task_verdict.py`）判。
  ⇒ 本组**不**读台账、**不**判任务死活；`0x800710E0` 在这里是"可解释的调度层码"（R658 受控实验定性）。

做法：`schtasks /Query /FO LIST /V` 一次取全部，解析 `TaskName:` / `Last Result:` / `Last Run Time:`；
★不用 CSV（列序/本地化不稳；首版按行内数字猜 ⇒ 把日期 2026 当结果码，29/29 假红）；
★接受负数码（R142）；输出按 UTF-8 解码（R84b 实测）。

判据：①`0` 成功；②**类别可接受**（未运行/被终止/环境类）；③**任务专属** `EXC`（自缩）；
      ★**陈旧（>STALE_HOURS）的非零码只作提示**（R144：结果码是上次计划运行的，不等于当前健康）。
"""
import datetime as dt
import re
import subprocess
import sys

PASSES, FAILS = [], []
OK = 0
STALE_HOURS = 24
CLASS_OK = {
    267011: "未运行（SCHED_S_TASK_HAS_NOT_RUN）",
    267009: "正在运行（SCHED_S_TASK_RUNNING，0x41301）",
    1073807364: "任务被终止（0x40010004，边界第 67 条）",
    -1073741510: "进程被终止（0xC000013A STATUS_CONTROL_C_EXIT）",
    # ★R658：原写「操作员/管理员拒绝请求（R146 双源确认）」——那个结论只确认了 Win32 码的**文本**，
    #   没有确认**触发条件**。受控实验（探针任务 + 1 秒内连发两次 `schtasks /run`）实测：
    #   第二次被拒时 `Last Result=-2147020576`、`Status=Running` ⇒ 真实语义是
    #   「这次启动请求被拒（上一实例仍在跑 / 重复触发）」，**不等于任务失败**。
    -2147020576: "启动请求被拒（0x800710E0；R658 受控实验：上一实例仍在跑/重复触发，Status 仍 Running）",
}
EXC = {
    "LWQuant-BreakoutMon": 1,
    # ★R506：日链在**收盘前**运行时，日线增量本就会自报 exit=2「本轮不适用」（设计内跳过），
    #   但下游「管道落地验证」仍判失败 ⇒ 整轮 status=failed ⇒ DailyRetry 重试 3 次后 rc=1。
    #   这是**已知设计缺陷**（见 docs/改造完成记录_20261123.md R505），不是数据问题
    #   （bars.db 当日数据是齐的）。★等"收盘前运行改判 no-op 成功"落地后，必须删掉这条。
    "LWQuant-DailyRetry": 1,
    # ★2026-11-27 R698：长任务（HFQ 回补，--limit 1200 分批）21:40 启动后 ~17min 被**外部终止**（Last Result=-1；
    #   日志只有心跳、无异常收尾，属"被杀"而非数据失败）。R698 已定位真因并修掉
    #   （载入阶段旧实现对 1,080 万行回表 >11min 0 输出 → 现 0.5s；抓取被 501 限流后每天只补 ~150 只
    #   → 现切东财兜底 + 边跑边落库），正常一轮 ~10min 可收尾。
    #   ⇒ 本行**保留为兜底**（人工 kill / 断网仍可能 -1）；若连续 3 日 Last Result=0 再删。
    "LWQuant-HfqBackfill": -1,
    # ★2026-11-28：FactorLifecycle 23:49 启动、~11min 被外部终止（Last Result=-1；日志停在
    #   「inst_hold 单因子超时」行，无异常收尾，可幂等重跑）⇒ 任务专属例外 -1。
    "LWQuant-FactorLifecycle": -1,
    # ★2026-11-30：DatasourceUpdate 09:26 轮 69/72 域完成（3 域未完成，非失败）⇒ rc=1；
    #   12:01 手动轮重跑中，22:15 定时轮会覆盖；任务专属例外。
    "LWQuant-DatasourceUpdate": 1,
}


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def verdict(task, code, age_h=None):
    if code == OK:
        return False, "成功"
    if code in CLASS_OK:
        return False, CLASS_OK[code]
    if EXC.get(task) == code:
        return False, "任务专属登记（%d）" % code
    if age_h is not None and age_h > STALE_HOURS:
        return False, "陈旧（%.1f 小时前，仅提示）" % age_h
    u = code & 0xFFFFFFFF
    if 0x00041300 <= u <= 0x00041306:   # ★R150：调度器**状态类**（SCHED_S_*，非失败）
        return False, "调度器状态码 0x%X（SCHED_S_*，非失败）" % u
    return True, "未登记的非零码 %d（需解释）" % code


_RE_NAME = r"^(?:TaskName|\u4efb\u52a1\u540d):\s*(.+?)\s*$"      # ★无控制台时 schtasks 出中文标签
_RE_RESULT = r"^(?:Last Result|\u4e0a\u6b21\u7ed3\u679c):\s*(-?\d+)\s*$"
_RE_TIME = r"^(?:Last Run Time|\u4e0a\u6b21\u8fd0\u884c\u65f6\u95f4):\s*(.+?)\s*$"


def decode_out(b):
    """schtasks 输出解码：先 utf-8（本机实测控制台态），失败回落 gbk（中文标签态）。"""
    b = b or b""
    try:
        return b.decode("utf-8")
    except UnicodeDecodeError:
        return b.decode("gbk", "replace")


def parse_list(raw):
    out, name, res = {}, None, None
    for l in raw.splitlines():
        m = re.match(_RE_NAME, l)
        if m:
            if name and res is not None:
                out[name] = res
            name, res = m.group(1).split(chr(92))[-1], None
            continue
        m = re.match(_RE_RESULT, l)
        if m:
            res = int(m.group(1))
            continue
        m = re.match(_RE_TIME, l)
        if m and name and res is not None:
            out[name] = res
            name = None
    if name and res is not None:
        out[name] = res
    return out


def ages():
    r = subprocess.run(["schtasks", "/Query", "/FO", "LIST", "/V"], capture_output=True)
    raw = decode_out(r.stdout)
    now, out, name = dt.datetime.now(), {}, None
    for l in raw.splitlines():
        m = re.match(_RE_NAME, l)
        if m:
            name = m.group(1).split(chr(92))[-1]
            continue
        m = re.match(_RE_TIME, l)
        if m and name:
            mm = re.match(r"^(\d{4})/(\d{1,2})/(\d{1,2})\s+(\d{1,2}):(\d{2}):(\d{2})\s*$", m.group(1))
            if not mm:
                continue
            try:
                out[name] = (now - dt.datetime(*[int(x) for x in mm.groups()])).total_seconds() / 3600.0
            except Exception:
                pass
    return out


print("== R145 组：任务结果码（三档 + 新鲜度）==")
print("-- A 反证 --")
check("A1 ★反证：陌生非零码(999999) + 新鲜 ⇒ 判红", verdict("X", 999999, 2.0)[0] is True)
check("A2 ★★反证：同码但陈旧（>24h）⇒ 不判红（只提示）", verdict("X", 267009, 72.0)[0] is False)
check("A3 ★反证：类别码判绿", verdict("X", -1073741510, 1.0)[0] is False)
EXC["LWQuant-__probe__"] = 1          # ★R155：A4 自包含（不再依赖真实 EXC 是否为空）
check("A4 ★反证：任务专属登记只对该任务生效",
      verdict("LWQuant-__probe__", 1, 1.0)[0] is False and verdict("LWQuant-Other", 1, 1.0)[0] is True)
del EXC["LWQuant-__probe__"]
SAMPLE = "TaskName:  \\A\nLast Result:  -1073741510\nTaskName:  \\B\nLast Result:  0\n"
check("A5 ★反证：解析器认得负数码", parse_list(SAMPLE) == {"A": -1073741510, "B": 0}, parse_list(SAMPLE))
print("-- B 实测 --")
raw = ""
try:
    r = subprocess.run(["schtasks", "/Query", "/FO", "LIST", "/V"], capture_output=True)
    raw = (r.stdout or b"").decode("utf-8", "replace")
except Exception as e:
    print("  [SKIP] schtasks 不可用：%s" % str(e)[:60])
res = {k: v for k, v in parse_list(raw).items() if k.startswith("LWQuant")}
ag = ages()
red, info = [], []
for name, code in sorted(res.items()):
    is_red, why = verdict(name, code, ag.get(name))
    if is_red:
        red.append("%s=%s（%s）" % (name, code, why))
    elif code:
        info.append("%s: %s%s" % (name, ("[陈旧] " if (ag.get(name) or 0) > STALE_HOURS else ""), why))
check("B1 LWQuant 任务：无「新鲜的未登记非零码」（解析 %d 个）" % len(res), not red,
      ("非零但可接受 %d 个（陈旧 %d 个）；" % (len(info), sum(1 for x in info if "陈旧" in x)) if info else "")
      + (("★不符 " + str(red)) if red else "无不符"))
check("B2 陈旧阈值与例外表自缩（EXC ≤ 5）", STALE_HOURS > 0 and len(EXC) <= 5,
      "STALE_HOURS=%d ｜ EXC=%d 条" % (STALE_HOURS, len(EXC)))
print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
if FAILS:
    for f in FAILS:
        print("   XX " + f)
sys.exit(1 if FAILS else 0)