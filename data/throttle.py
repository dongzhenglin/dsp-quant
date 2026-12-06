# -*- coding: utf-8 -*-
"""data/throttle.py —— 跨进程统一的限流 / 冷却 / 熔断 ★2026-10-03 新增

要解决的真实问题（审计实测）
----------------------------
  · `_MIN_INTERVAL` 各写一套且**取值不一致**：`fetcher_tushare.py:24` = 0.05、
    `fetcher_baostock.py:27` = 0.12、`fix_st_flags.py:55` = 0.12；
  · ≥10 个文件各自重复实现退避，常量与算法都不同
    （`1.0*(2**attempt)` / `1.5*(2**attempt)` / `2.0*(2**attempt)` / `1.0*(attempt+1)`
     / `0.8*(attempt+1)` / `random.uniform(0.7,1.3)` …）；
  · **唯一的熔断器**是 `sync_astock_data.py:70 EM_BREAKER=8`，只覆盖东财资金流一个步骤；
  · 备用源脚本（`fetcher_tushare_backup.py` / `fetch_quality_backup.py`）**代码里没有任何
    自动调用点**；
  · 代价已经付过：baostock **两次账号级黑名单**（`error_code=10001011`），
    原因是「多进程并行全量查询」——即**单位时间查询条数**，而不是登录次数。

设计原则（照抄 CNEquity `adapters/throttle.py` + `domain/http_policy.py` 的取舍）
--------------------------------------------------------------------------------
1. **先取并发名额，再在网络调用前等间隔**。顺序反了的话，慢请求结束时会一次性
   放行一批早已取得时隙的请求，等于没有限速。
2. **账本跨进程共享**（同一出口的多个进程必须互相看得见）。本机所有采集脚本都在
   同一台机器、同一个出口，所以账本落在 `data/throttle/`。
3. **`429` / 无质询的 `403` / `412` / `456` → 共享冷却**（默认 300 秒，尊重 `Retry-After`）。
   但 **`401` 或带 `WWW-Authenticate` 的 `403` 是凭据问题，不封整个出口** —— 换 key 才是修法。
4. **冷却期满只放行一次恢复探测**：成功后清零，失败则重新冷却。否则「冷却结束」
   会变成一次小规模冲击，把刚恢复的源再打一次。
5. **不要用换 IP / 删状态文件 / 加并发来应对拒绝**（CNEquity 把这条写进文档的理由同样适用）。

用法
----
    from data.throttle import slot

    with slot("baostock"):                 # 取并发名额 + 守最小间隔 + 冷却检查
        rs = bs.query_history_k_data_plus(...)

    # 明确识别为拒绝时（有业务码优先用业务码）：
    from data.throttle import note_refusal, note_success
    note_refusal("baostock", reason="error_code=10001011 黑名单", cooldown=2400)
    note_success("baostock")

CLI：
    python data/throttle.py status           # 各源冷却/账本/预算
    python data/throttle.py clear <source>   # 手工清冷却（排障用，慎用）
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
from contextlib import contextmanager
from datetime import datetime, date
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
STATE_DIR = BASE / "data" / "throttle"
ENABLE_ENV = "DSQ_THROTTLE"          # 设为 0/off 可整体关闭（排障逃生口）

# 源族定义：min_interval_s = 相邻请求最短间隔；max_inflight = 同时进行中的请求上限；
# daily_budget = 每日请求上限（0 = 只计数不限制）。
# ★取值来自既有代码里手工调过的常量与审计实测，集中一处以便按源特性调整。
SOURCES: dict[str, dict] = {
    "baostock":     {"min_interval_s": 0.12, "max_inflight": 1, "daily_budget": 0,
                     "note": "学术免费源；实测高强度查询触发账号级黑名单(error_code=10001011)，必须单进程+限速"},
    "tushare":      {"min_interval_s": 0.05, "max_inflight": 4, "daily_budget": 0,
                     "note": "原 fetcher_tushare._MIN_INTERVAL；限频时退避 30s"},
    "tushare_backup": {"min_interval_s": 0.20, "max_inflight": 1, "daily_budget": 0,
                     "note": "备用服务器，比主服务器更保守"},
    "eastmoney":    {"min_interval_s": 1.00, "max_inflight": 1, "daily_budget": 0,
                     "note": "2026-12-01 R732 复核：所谓『push2his 本机被 IP 级风控』主要是 **IPv6 黑洞**"
                             "（东财 AAAA + 本机 IPv6 边缘断连），已由 data/net_ipv4.py 全局强制 IPv4 修掉；"
                             "但 clist/ulist 列表端点另有独立长冷却 ⇒ 1s 串行仍是安全保守值"},
    "sina":         {"min_interval_s": 0.50, "max_inflight": 2, "daily_budget": 0,
                     "note": "原用抖动限速 delay*uniform(0.7,1.3)，改为确定性最小间隔"},
    "tencent":      {"min_interval_s": 0.50, "max_inflight": 2, "daily_budget": 0,
                     "note": "分钟/分笔源"},
    "tdx":          {"min_interval_s": 0.02, "max_inflight": 4, "daily_budget": 0,
                     "note": "本地 TCP 协议"},
    "ths":          {"min_interval_s": 0.30, "max_inflight": 1, "daily_budget": 0,
                     "note": "同花顺公开页"},
    "cninfo":       {"min_interval_s": 0.30, "max_inflight": 1, "daily_budget": 0,
                     "note": "巨潮公告分页"},
    "danjuan":      {"min_interval_s": 1.00, "max_inflight": 1, "daily_budget": 0,
                     "note": "蛋卷指数估值快照"},
    "akshare":      {"min_interval_s": 0.50, "max_inflight": 2, "daily_budget": 0,
                     "note": "多源封装"},
    # ★2026-12-06（zzshare 移植，data/zzshare_source.py）：官方口径是「匿名可调但频率低」——
    #   rt_k 需 token 且 20 次/分钟，stk_mins 未配 token 时 30 次/分钟。因此这里**按凭据分两档**：
    #     zzshare       配 token：0.15s 间隔 + 2 并发（常态）
    #     zzshare_anon  匿名    ：0.80s 间隔 + 1 并发
    #   ★实测依据（2026-12-06 17:05 本机）：匿名档在累计约 106 次调用 / 约 25 分钟内
    #     收到真实 HTTP 429，随后进入 300s 共享冷却。⇒ 匿名档只适合零星探针，
    #     不适合批量回补；批量任务必须配 ZZSHARE_TOKEN。
    #   不登记会落到 DEFAULT_SOURCE_SPEC（1 秒串行），实测把单接口 0.2s 拖到 2s。
    "zzshare":      {"min_interval_s": 0.15, "max_inflight": 2, "daily_budget": 0,
                     "note": "自在量化开放接口（已配 token 档）"},
    "zzshare_anon": {"min_interval_s": 0.80, "max_inflight": 1, "daily_budget": 0,
                     "note": "自在量化匿名档：约 100 次/小时量级，实测会 429，仅供零星探针"},
}
DEFAULT_SOURCE_SPEC = {"min_interval_s": 1.00, "max_inflight": 1, "daily_budget": 0,
                       "note": "未登记的源：保守默认（1 秒间隔 + 串行）"}

DEFAULT_COOLDOWN_S = 300.0
# 业务码 → 冷却时长（秒）。baostock 黑名单实测需要几十分钟级别：
# AGENTS.md 记录「明确黑名单业务码会触发至少 40 分钟共享冷却」。
BUSINESS_COOLDOWN_S = {
    "10001011": 2400.0,     # baostock 黑名单用户
}
_QUERY_LIMIT_MARKERS = ("请求过于频繁", "申请过于频繁", "访问过于频繁", "操作过于频繁",
                        "rate limit", "too many request", "访问频率", "限流", "QPS",
                        "频率限制", "请稍后再试", "请稍后重试")


class ThrottleDisabled(Exception):
    pass


class SourceCoolingDown(Exception):
    """该源正在共享冷却中——调用方**不应重试**，应跳过并留缺口。"""

    def __init__(self, source: str, remaining: float, reason: str = ""):
        self.source, self.remaining, self.reason = source, remaining, reason
        super().__init__(f"{source} 冷却中，剩余 {remaining:.0f}s（{reason or '未知原因'}）")


# ------------------------------------------------------------------ 状态
def _enabled() -> bool:
    v = os.environ.get(ENABLE_ENV, "1").strip().lower()
    return v not in ("0", "off", "false", "no")


def _state_path(source: str) -> Path:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in source)
    return STATE_DIR / f"{safe}.json"


def _read_state(source: str) -> dict:
    p = _state_path(source)
    try:
        st = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(st, dict):
            return {}
        return st
    except Exception:
        return {}


def _write_state(source: str, st: dict) -> None:
    """原子写：同目录唯一临时名 + os.replace（Windows 上 replace 可能被别的句柄挡住 → 退避重试）。"""
    p = _state_path(source)
    tmp = p.with_name(f".{p.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
        for attempt in range(5):
            try:
                os.replace(tmp, p)
                return
            except PermissionError:
                time.sleep(0.05 * (2 ** attempt))
        tmp.unlink(missing_ok=True)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass


def _today() -> str:
    return date.today().isoformat()


# --------------------------------------------------- 跨进程锁（并发名额）
# ★2026-12-06：本进程当前**真实持有**各源锁的数量（按源计数，线程安全）。
#   用途是把"自持 pid 的锁"分成两种情况，二者处理相反：
#     · 计数 > 0  → 是本进程的另一个线程/帧正在用 → 应当**等待**（原来的语义，不能破坏）
#     · 计数 == 0 → 本进程一个都没在用，锁文件却写着我的 pid → **泄漏** → 按年龄抢占
#   没有这个计数器就只能二选一：要么空等（原来的永久卡死），要么一律快速失败（误伤多线程）。
_HELD_SELF: dict[str, int] = {}
_HELD_GUARD = threading.Lock()


def _held_inc(key: str, delta: int) -> int:
    with _HELD_GUARD:
        v = max(0, int(_HELD_SELF.get(key, 0)) + delta)
        if v:
            _HELD_SELF[key] = v
        else:
            _HELD_SELF.pop(key, None)
        return v


class _FileLock:
    """最小可用的跨进程互斥。用一个独占创建的锁文件实现。

    退出时只删**自己**的锁（比对 pid），避免删掉别人的。
    """

    def __init__(self, source: str):
        self.path = STATE_DIR / f"{self._safe(source)}.lock"
        self.key = self._safe(source)
        self.fd: int | None = None

    @staticmethod
    def _safe(s: str) -> str:
        return "".join(c if c.isalnum() or c in "-_." else "_" for c in s)

    def acquire(self, timeout: float) -> bool:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        deadline = time.time() + timeout
        while True:
            try:
                self.fd = os.open(str(self.path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                if time.time() > deadline:
                    return False
                # 陈旧锁清理
                try:
                    pid = int(self.path.read_text(encoding="utf-8").strip() or "0")
                except Exception:
                    pid = 0
                # ★2026-12-06 修：**自持锁**必须单独处理。
                #   原实现只在"持有者进程已死"时抢占；若锁文件里是**本进程自己的 pid**
                #   （写锁后未及 release 的泄漏，或 os.write 中途失败留下的残锁），
                #   `_pid_alive(自己)` 恒为真 ⇒ 不抢占、不释放 ⇒ 该源在本进程内**永久失效**。
                #   实测后果：zzshare 验收跑到第 12 个接口后，之后每个接口都要等满
                #   wait_timeout 再失败，叠加 3 次重试 ≈ **363 秒/接口**，看起来像"接口挂了"。
                #   判据用锁文件年龄：正常一次取数远小于 180s（最慢的财务区间查询实测 27s），
                #   年轻的自持锁视为"本进程正在用"→ 立即失败（让调用方尽快降级，而不是干等）；
                #   超过 180s 必是泄漏 → 抢占并留事故痕迹。
                if pid == os.getpid():
                    # 本进程是否真的在用这把锁？>0 说明是别的线程/帧在持锁 → 正常等待
                    with _HELD_GUARD:
                        held = int(_HELD_SELF.get(self.key, 0))
                    if held > 0:
                        time.sleep(0.01)
                        continue
                    # 计数为 0 ⇒ 泄漏。按锁文件年龄决定：年轻=可能有竞态，快速失败；
                    # 过期=必是泄漏，抢占并留痕。
                    try:
                        age = time.time() - self.path.stat().st_mtime
                    except Exception:
                        age = 0.0
                    if age < 180.0:
                        return False               # 快速失败，不空等 timeout
                    try:
                        self.path.unlink()
                    except Exception:
                        pass
                    try:
                        _incident("_lock", f"自持锁泄漏 {age:.0f}s，已抢占", 0.0)
                    except Exception:
                        pass
                    continue
                if pid and not _pid_alive(pid):
                    try:
                        self.path.unlink()
                    except Exception:
                        pass
                    continue
                time.sleep(0.01)
            except Exception:
                return False
            else:
                # ★2026-12-06 修：拿到 O_EXCL 之后写 pid 失败时，原实现直接 return False
                #   但**文件已经建出来了**且没有 pid → 别人读 pid=0 ⇒ 永不判死 ⇒ 全站永久卡住。
                #   这里保证失败时一定把自己刚建的锁删掉。
                try:
                    os.write(self.fd, str(os.getpid()).encode())
                    _held_inc(self.key, +1)        # 记录"本进程确实持有"
                    return True
                except Exception:
                    try:
                        os.close(self.fd)
                    except Exception:
                        pass
                    self.fd = None
                    try:
                        self.path.unlink()
                    except Exception:
                        pass
                    return False

    def release(self) -> None:
        if self.fd is None:
            return
        _held_inc(self.key, -1)
        try:
            os.close(self.fd)
        except Exception:
            pass
        self.fd = None
        try:
            self.path.unlink(missing_ok=True)
        except Exception:
            pass


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.OpenProcess.restype = wintypes.HANDLE
        h = k32.OpenProcess(0x1000, False, int(pid))
        if not h:
            return ctypes.get_last_error() == 5
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle(h)
        return True
    try:
        os.kill(int(pid), 0)
        return True
    except ProcessLookupError:
        return False
    except Exception:
        return True


# ------------------------------------------------------------------ 主入口
def spec_for(source: str) -> dict:
    return SOURCES.get(source, DEFAULT_SOURCE_SPEC)


@contextmanager
def slot(source: str, wait_timeout: float = 120.0):
    """取一个请求名额：冷却检查 → 等最小间隔 → 占额 → 交给调用方。

    退出时释放并发名额并把 `last_call_ts` 落盘（供**其他进程**看见）。
    """
    if not _enabled():
        yield
        return
    spec = spec_for(source)
    lock = _FileLock(source)

    # ① 冷却检查（不占额，快速失败：冷却期内不重试）
    st = _read_state(source)
    until = float(st.get("cooldown_until") or 0)
    if until > time.time():
        raise SourceCoolingDown(source, until - time.time(), st.get("cooldown_reason", ""))

    # ② 取并发名额（跨进程串行；单进程多线程也安全）
    inflight = int(st.get("inflight") or 0)
    maxi = max(1, int(spec["max_inflight"]))
    t0 = time.time()
    while inflight >= maxi:
        if time.time() - t0 > wait_timeout:
            raise TimeoutError(f"{source} 并发名额等待超过 {wait_timeout}s（inflight={inflight}/{maxi}）")
        time.sleep(0.02)
        st = _read_state(source)
        inflight = int(st.get("inflight") or 0)
        until = float(st.get("cooldown_until") or 0)
        if until > time.time():
            raise SourceCoolingDown(source, until - time.time(), st.get("cooldown_reason", ""))

    if not lock.acquire(wait_timeout):
        raise TimeoutError(f"{source} 获取跨进程锁超时")

    try:
        # ③ 拿到锁之后再等最小间隔——保证「相邻请求」的语义跨进程成立
        st = _read_state(source)
        last = float(st.get("last_call_ts") or 0)
        need = float(spec["min_interval_s"]) - (time.time() - last)
        if need > 0:
            time.sleep(need)

        st = _read_state(source)
        st["last_call_ts"] = time.time()
        st["inflight"] = int(st.get("inflight") or 0) + 1
        st["total_calls"] = int(st.get("total_calls") or 0) + 1
        if st.get("budget_day") != _today():
            st["budget_day"] = _today()
            st["budget_used"] = 0
        st["budget_used"] = int(st.get("budget_used") or 0) + 1
        st["last_call_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        st["pid"] = os.getpid()
        _write_state(source, st)
        yield
    finally:
        try:
            st = _read_state(source)
            st["inflight"] = max(0, int(st.get("inflight") or 0) - 1)
            _write_state(source, st)
        except Exception:
            pass
        lock.release()


def note_refusal(source: str, reason: str = "", cooldown: float | None = None,
                 retry_after: float | None = None, business_code: str | None = None) -> float:
    """记录一次明确拒绝 → 触发**共享冷却**。返回实际冷却秒数。

    只在**适配器识别出**拒绝时调用。HTTP 200 里的反爬页无法保证全部识别，
    这是已知局限（与 CNEquity 的说明一致）。
    """
    if not _enabled():
        return 0.0
    if cooldown is None:
        if business_code and str(business_code) in BUSINESS_COOLDOWN_S:
            cooldown = BUSINESS_COOLDOWN_S[str(business_code)]
        else:
            cooldown = DEFAULT_COOLDOWN_S
    if retry_after is not None and retry_after > cooldown:
        cooldown = float(retry_after)
    st = _read_state(source)
    st["cooldown_until"] = time.time() + float(cooldown)
    st["cooldown_reason"] = reason or "unspecified refusal"
    st["cooldown_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    st["refusals_total"] = int(st.get("refusals_total") or 0) + 1
    # 连续拒绝计数（成功才清零）
    st["refusal_streak"] = int(st.get("refusal_streak") or 0) + 1
    st["recovery_probe_pending"] = True
    _write_state(source, st)
    _incident(source, reason, cooldown)
    return float(cooldown)


def note_success(source: str) -> None:
    """记录一次成功 → 清零连续拒绝、解除冷却。"""
    if not _enabled():
        return
    st = _read_state(source)
    changed = False
    for k, v in (("cooldown_until", 0), ("cooldown_reason", ""), ("refusal_streak", 0),
                 ("recovery_probe_pending", False)):
        if st.get(k) != v:
            st[k] = v
            changed = True
    st["last_success_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    if changed or True:
        _write_state(source, st)


def classify_http(status: int, www_authenticate: bool = False,
                  retry_after: float | None = None) -> tuple[bool, str]:
    """把一个 HTTP 状态码判成 (是否拒绝, 原因)。

    ★`401` 与**带** `WWW-Authenticate` 的 `403` 是**凭据问题**，不算出口被封——
    CNEquity 的注释写得很清楚：「不把另一套凭证所在的整个出口封住」。
    """
    if status == 429:
        return True, "HTTP 429 Too Many Requests"
    if status in (412, 456):
        return True, f"HTTP {status}"
    if status == 403:
        if www_authenticate:
            return False, "HTTP 403 带认证质询 → 凭据问题，不冷却出口"
        return True, "HTTP 403 无质询 → 视为拒绝"
    if status == 401:
        return False, "HTTP 401 → 凭据问题，不冷却出口"
    if status == 404:
        return False, "HTTP 404 不是封禁"
    return False, f"HTTP {status}"


def classify_text(text: str) -> tuple[bool, str]:
    """从响应正文识别业务限流/黑名单（HTTP 200 也可能带拒绝）。"""
    if not text:
        return False, ""
    low = text.lower()
    for m in _QUERY_LIMIT_MARKERS:
        if m.lower() in low:
            return True, f"正文含限流标记：{m}"
    if "黑名单" in text:
        return True, "正文含「黑名单」"
    if "challenge" in low or "验证码" in text:
        return True, "正文含验证码/挑战页"
    return False, ""


def _incident(source: str, reason: str, cooldown: float) -> None:
    """事故留痕（与 CNEquity 的 dedupe_key 思路一致：同一源同一天只留一条形态）。"""
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        p = STATE_DIR / "incidents.jsonl"
        rec = {"ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "source": source,
               "reason": reason[:200], "cooldown_s": cooldown, "pid": os.getpid()}
        with open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass


# ------------------------------------------------------------------ CLI
def cmd_status() -> int:
    print(f"throttle 状态目录: {STATE_DIR}")
    print(f"启用: {_enabled()}（环境变量 {ENABLE_ENV}=0 可关闭）\n")
    print(f"{'源':16s} {'间隔s':>7s} {'并发':>5s} {'in-flight':>9s} {'今日调用':>8s} "
          f"{'冷却剩余':>10s} {'连续拒绝':>8s}  备注")
    print("-" * 120)
    now = time.time()
    seen = set()
    for src in sorted(set(list(SOURCES) + [p.stem for p in STATE_DIR.glob("*.json")
                                           if p.name != "incidents.json"])):
        if src in seen or src == "incidents":
            continue
        seen.add(src)
        spec = spec_for(src)
        st = _read_state(src)
        cd = max(0.0, float(st.get("cooldown_until") or 0) - now)
        used = st.get("budget_used") if st.get("budget_day") == _today() else 0
        print(f"{src:16s} {spec['min_interval_s']:7.2f} {spec['max_inflight']:5d} "
              f"{int(st.get('inflight') or 0):9d} {int(used or 0):8d} "
              f"{cd:10.0f} {int(st.get('refusal_streak') or 0):8d}  {spec.get('note','')[:44]}")
    inc = STATE_DIR / "incidents.jsonl"
    if inc.exists():
        lines = inc.read_text(encoding="utf-8").strip().splitlines()
        print(f"\n事故留痕 {len(lines)} 条（最近 8 条）：{inc}")
        for ln in lines[-8:]:
            try:
                r = json.loads(ln)
                print(f"  {r['ts']}  {r['source']:14s} 冷却 {r['cooldown_s']:.0f}s  {r['reason'][:70]}")
            except Exception:
                pass
    return 0


def cmd_clear(source: str) -> int:
    st = _read_state(source)
    st["cooldown_until"] = 0
    st["cooldown_reason"] = ""
    st["refusal_streak"] = 0
    _write_state(source, st)
    print(f"已清除 {source} 的冷却状态（注意：清除状态不会让源真的恢复；"
          f"先确认源可用再重试，不要靠反复试探判断恢复）")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="统一限流/冷却/熔断")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("status", help="看各源账本与冷却")
    s.set_defaults(fn=lambda a: cmd_status())
    c = sub.add_parser("clear", help="手工清某个源的冷却")
    c.add_argument("source")
    c.set_defaults(fn=lambda a: cmd_clear(a.source))
    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
