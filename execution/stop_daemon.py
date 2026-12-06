# -*- coding: utf-8 -*-
"""
execution/stop_daemon.py — 止损/止盈执行守护（加固版）

与既有模块的分工：
  risk/stop_rules.py  : **规则**判定（硬止损/时间止损/ATR/移动止损/止盈），纯函数
  本模块              : **执行**与**可靠性**——盯价、触发、下单、失败重试、告警
不重复实现规则逻辑，而是调用 StopRules.check()，避免"两套止损口径"。

本模块修正了审计中发现的两个静默失效缺陷：

修正 C3「止损卖出失败后被静默关闭」：
  原实现：卖出失败时异常被吞掉，随后无条件把监控置为 disabled。
  后果：该标的**永久失去保护**，不重试、不告警——而使用者以为还有保护。
  本模块：失败后**保持监控、记录尝试次数、按退避重试，并写告警**；
          仅当卖出**确认成功**才解除监控；达到最大尝试次数后转 needs_manual
          状态并抛出**严重告警**（停止重试但不静默——必须人工可见）。

修正 C4「entry_price 缺失时止损静默不生效」：
  原实现：entry_price<=0 时所有百分比规则都不触发，且无任何提示。
  本模块：注册时即校验，缺失则**拒绝注册并告警**（require_entry_price）。

另加一层防护（同类静默失效）：
  行情陈旧/取不到时**不用旧价判定**（用过期价会让止损该触发却没触发），
  而是跳过并告警。价格来源见 paper_broker.BarsPriceProvider。
"""
import logging
import threading
import time
from datetime import datetime
from typing import Callable, Dict, List, Optional

from . import codes
from . import logic_rules
from .broker_base import BrokerError
from .logic_rules import enabled as logic_enabled
from .store import ExecutionStore, now_iso

import sys
# ★2026-09-25：本机控制台默认 GBK，直接 print emoji 会 UnicodeEncodeError（退出码 1）
#   → 统一强制 UTF-8（惯例同 scripts/install_tasks.py:26-30）；不删 emoji（它们写入 JSON/前端可见文案）。
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

logger = logging.getLogger(__name__)

#: A 股一手
LOT = 100

#: 可能出现的监控状态
STATE_WATCHING = "watching"
STATE_EXITING = "exiting"
STATE_RETRY_PENDING = "retry_pending"
STATE_EXITED = "exited"
STATE_NEEDS_MANUAL = "needs_manual"


def _round_lot(qty: int) -> int:
    """向下取整到一手；不足一手但确实要卖时至少卖一手。"""
    qty = int(qty)
    if qty <= 0:
        return 0
    lots = qty // LOT
    return lots * LOT if lots > 0 else min(qty, LOT)


class StopDaemon:
    """止损执行守护。

    参数：
      cfg      : ExecutionConfig
      store    : ExecutionStore
      price_of : Callable[[str], Tuple[Optional[float], Optional[str]]] 取 (价, 日期)
      submit_exit : Callable[[str, int, str], dict] 执行卖出，返回
                    {"ok": bool, "message": str, "order_id": str}
      rule_config : 传给 risk.stop_rules.StopRules 的配置（来自 params.yaml risk 段）
    """

    def __init__(self, cfg, store: ExecutionStore,
                 price_of: Callable[[str], tuple],
                 submit_exit: Callable[[str, int, str], dict],
                 rule_config: Optional[dict] = None,
                 features=None):
        from risk.stop_rules import StopRules       # 复用既有规则引擎
        from .features import PriceHistory
        from .stop_policy import build_policy

        self.cfg = cfg
        self.store = store
        self.price_of = price_of
        self.submit_exit = submit_exit
        self._build_policy = build_policy
        self._StopRules = StopRules

        #: 未指定机会类型时的兜底规则配置（来自 params.yaml risk 段或内置缺省）
        self.default_rule_config = dict(rule_config or {})
        self.rules = StopRules(self.default_rule_config)

        # 特征层：提供 ATR / 均线 / 极值（此前缺失，导致这三类规则永不触发）
        self.features_enabled = bool(cfg.dget("features", "enabled", True))
        if features is not None:
            self.features = features
        elif self.features_enabled:
            self.features = PriceHistory(
                adjust=str(cfg.dget("features", "price_adjust", "none") or "none"),
                cache_ttl_sec=int(cfg.dget("features", "cache_ttl_sec", 300) or 300),
                max_staleness_days=self._stale_days(),
            )
        else:
            self.features = None
        self.atr_window = int(cfg.dget("features", "atr_window", 14) or 14)
        self.ma_fallback_window = int(cfg.dget("features", "ma_fallback_window", 50) or 50)

        #: 按机会类型缓存的策略与规则引擎（避免每个标的重复构建）
        self._policy_cache: Dict[str, object] = {}
        self._rules_cache: Dict[tuple, object] = {}
        self.feature_skips = 0        # 因缺特征而跳过的规则条数（观测用）

        self.poll_interval = int(cfg.dget("stop_daemon", "poll_interval_seconds", 5) or 5)
        self.on_failure = str(cfg.dget("stop_daemon", "on_exit_failure", "retry") or "retry")
        self.max_attempts = int(cfg.dget("stop_daemon", "max_exit_attempts", 5) or 5)
        self.backoff = int(cfg.dget("stop_daemon", "retry_backoff_seconds", 10) or 0)
        self.require_entry = bool(cfg.dget("stop_daemon", "require_entry_price", True))
        self.max_stale_days = int(cfg.dget("stop_daemon", "max_price_staleness_days", 7) or 0)
        self.echo_alerts = bool(cfg.dget("alerts", "echo_to_stdout", True))
        self.max_alert_chars = int(cfg.dget("alerts", "max_message_chars", 800) or 800)

        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._alerted = set()            # 已告警的 (code, kind, level)，避免刷屏
        self.last_tick_at: Optional[float] = None
        self.ticks = 0
        self.triggers = 0
        self.check_errors = 0            # 单标的巡检异常次数（隔离后计数）

    # ---------- 告警 ----------
    def _alert(self, level: str, kind: str, message: str, code: str = "",
               once: bool = True) -> None:
        """写告警。

        去重键是 **(code, kind, level)** 而非 (code, kind)：
        否则「先 error 级告警、后升级为 critical」会被去重吞掉升级——
        而升级恰恰是最需要被看见的那一次（例如止损重试超限转人工）。
        """
        key = (code, kind, str(level))
        if once and key in self._alerted:
            return
        self._alerted.add(key)
        try:
            self.store.raise_alert(level, kind, message, code=code,
                                   max_chars=self.max_alert_chars)
        except Exception:
            logger.exception("写告警失败")
        if self.echo_alerts:
            logger.warning("[止损告警][%s] %s %s", level, code, message)

    def _clear_alert(self, code: str, kind: str) -> None:
        """清除该 (code, kind) 下**所有级别**的去重标记与未决告警。"""
        self._alerted = {k for k in self._alerted
                         if not (len(k) == 3 and k[0] == code and k[1] == kind)}
        try:
            self.store.resolve_alerts(code, kind)
        except Exception:
            pass

    def _stale_days(self) -> int:
        """行情最大可接受陈旧度（自然日）。"""
        return int(self.cfg.dget("stop_daemon", "max_price_staleness_days", 7) or 0)

    # ---------- 注册 ----------
    def register(self, code: str, entry_price: float, qty: int,
                 account: str = "", plan_id: str = "",
                 peak_price: Optional[float] = None,
                 otype: str = "", pivot_price: Optional[float] = None,
                 score: Optional[float] = None,
                 entry_date: str = "") -> dict:
        """注册一个止损监控。entry_price 缺失即拒绝（修正 C4）。

        参数补充（本次接线）：
          otype       : 机会类型（value/breakout/reversal/...）→ 决定用哪套差异化止损。
                        留空则用 params.yaml risk 段的兜底配置。
          pivot_price : 突破点/前高（来自入场决策）。**必须由调用方提供**——
                        从行情反推"突破点"是另一种语义，会静默改变止损位置，故不做推断。
          score       : Pitch 分（用于 type_stop_plan 微调回撤容忍）。
        """
        try:
            key = codes.normalize(code)
        except codes.CodeFormatError as exc:
            msg = "代码非法，拒绝注册止损: %s (%s)" % (code, exc)
            self._alert("error", "stop_bad_code", msg, code=str(code))
            return {"ok": False, "msg": msg}

        try:
            entry = float(entry_price or 0.0)
        except (TypeError, ValueError):
            entry = 0.0

        if entry <= 0 and self.require_entry:
            msg = ("%s 未提供有效成本价(entry_price=%r)，所有百分比止损规则都会失效，"
                   "拒绝注册" % (key, entry_price))
            self._alert("error", "stop_missing_entry", msg, code=key)
            return {"ok": False, "msg": msg}

        qty = int(qty or 0)
        if qty <= 0:
            msg = "%s 持仓数量为 %d，拒绝注册止损" % (key, qty)
            self._alert("error", "stop_bad_qty", msg, code=key)
            return {"ok": False, "msg": msg}

        existing = self.store.get_stop(key) or {}
        peak = float(peak_price or entry or existing.get("peak_price") or 0.0)
        otype_v = str(otype or existing.get("otype") or "").strip()
        pivot_v = pivot_price if pivot_price is not None else existing.get("pivot_price")
        score_v = score if score is not None else existing.get("score")
        # 入场日期：用于「跌破入场前 N 日低点」这类规则。
        # 它必须取自**实际入场**，不能用行情最新日或注册时刻凑——
        # 支撑位要按入场当时可见的历史算。
        entry_date_v = (str(entry_date)[:10] if entry_date
                        else (existing.get("entry_date") or now_iso()[:10]))

        self.store.upsert_stop({
            "code": key, "account": account, "entry_price": entry, "qty": qty,
            "enabled": True, "state": STATE_WATCHING, "peak_price": peak,
            "exit_attempts": 0, "next_retry_at": 0.0, "last_error": None,
            "plan_id": plan_id,
            "otype": otype_v or None, "pivot_price": pivot_v, "score": score_v,
            "entry_date": entry_date_v,
        })
        self._clear_alert(key, "stop_exit_failed")
        self._clear_alert(key, "stop_missing_entry")

        policy = self._policy(otype_v, score_v)
        # 突突破点类规则若没给突破点，必须**显式可见**——否则支撑止损静默不生效
        if policy.needs.get("need_pivot") and not pivot_v:
            self._alert("warning", "stop_missing_pivot",
                        "%s 类型为 %s，该类型含「突破点下方止损」，但未提供 pivot_price，"
                        "该条规则不会生效（其余规则照常）" % (key, policy.otype or "default"),
                        code=key)
        self.store.log_event(
            "stop_registered",
            "entry=%.4f qty=%d peak=%.4f otype=%s pivot=%s | %s"
            % (entry, qty, peak, policy.otype or "-", pivot_v, policy.describe()),
            plan_id=plan_id)
        return {"ok": True, "code": key, "entry_price": entry, "qty": qty,
                "otype": policy.otype, "policy": policy.describe(),
                "manual_review": policy.manual_review,
                "inactive": policy.inactive}

    def unregister(self, code: str) -> bool:
        try:
            key = codes.normalize(code)
        except codes.CodeFormatError:
            return False
        ok = self.store.delete_stop(key)
        if ok:
            self.store.log_event("stop_unregistered", "", client_order_id="")
        return ok

    # ---------- 单次巡检 ----------
    def _qty_to_exit(self, decision, held: int) -> int:
        """由 StopRules 的动作决定卖出数量。"""
        action = str(getattr(decision, "action", "") or "")
        if "全部" in action:
            return held
        if "分批" in action:
            return _round_lot(max(1, held // 2))
        return held

    def _hold_weeks(self, created_at: Optional[str]) -> float:
        if not created_at:
            return 0.0
        try:
            d0 = datetime.strptime(str(created_at)[:19], "%Y-%m-%dT%H:%M:%S")
        except ValueError:
            try:
                d0 = datetime.strptime(str(created_at)[:10], "%Y-%m-%d")
            except ValueError:
                return 0.0
        return max(0.0, (datetime.now() - d0).total_seconds() / (7 * 86400.0))

    # ---------- 策略与特征 ----------
    def _policy(self, otype: str = "", score=None):
        """按机会类型取（并缓存）止损策略。otype 为空则用兜底配置。"""
        cache_key = "%s|%s" % (otype or "", "" if score is None else score)
        pol = self._policy_cache.get(cache_key)
        if pol is None:
            if otype:
                pol = self._build_policy(otype, score, atr_window=self.atr_window)
            else:
                pol = self._build_policy("", score, atr_window=self.atr_window)
                # 无类型：用 params.yaml risk 段（或内置缺省）作为规则配置
                pol.rule_config = dict(self.default_rule_config)
                pol.needs = {"atr_window": None, "ma_window": None,
                             "need_pivot": False, "need_peak": True}
            self._policy_cache[cache_key] = pol
        return pol

    def _rules_for(self, rule_config: dict):
        """按规则配置取（并缓存）StopRules 实例——不同类型对应不同参数。"""
        sig = tuple(sorted((k, repr(v)) for k, v in (rule_config or {}).items()))
        r = self._rules_cache.get(sig)
        if r is None:
            r = self._StopRules(dict(rule_config or {}))
            self._rules_cache[sig] = r
        return r

    def _gather_features(self, rec: dict, policy) -> tuple:
        """取这套规则需要的行情特征。返回 (kwargs, skipped 说明列表)。

        取不到的**不编造**：返回空 kwargs 并记录 skipped，
        让对应规则既不触发也不报错——但该"不生效"必须可见（写 last_skip_reason + 告警）。
        """
        skipped: List[str] = []
        if self.features is None:
            return {}, (["特征层未启用"] if (policy.rule_config or {}).get("atr_stop_mult")
                        or (policy.needs or {}).get("ma_window") else [])

        kwargs: Dict[str, float] = {}
        needs = policy.needs or {}

        atr_w = needs.get("atr_window")
        if atr_w:
            atr = self.features.atr(rec["code"], int(atr_w))
            if atr is None:
                skipped.append("ATR(%d) 历史不足或不可用" % int(atr_w))
            else:
                kwargs["atr"] = atr

        ma_w = needs.get("ma_window")
        if ma_w:
            ma = self.features.ma(rec["code"], int(ma_w))
            if ma is None:
                skipped.append("MA%d 历史不足或不可用" % int(ma_w))
            else:
                kwargs["ma_50"] = ma          # StopRules 的入参名固定为 ma_50

        pivot = rec.get("pivot_price")
        if pivot:
            kwargs["pivot_price"] = float(pivot)
        elif needs.get("need_pivot"):
            skipped.append("未提供突破点(pivot_price)，支撑止损未生效")

        return kwargs, skipped

    # ---------- 单次巡检 ----------
    def poll_once(self) -> List[dict]:
        """跑一轮巡检，返回本轮触发的动作列表（便于测试与观测）。

        每个标的**独立异常隔离**：单个标的的规则配置或数据异常不得中断整轮巡检。
        原实现没有这层隔离——一条坏规则（例如 None 透传进 StopRules 引发 TypeError）
        会让其余**所有**持仓的止损都不再被检查，且只留一行日志。
        """
        self.ticks += 1
        self.last_tick_at = time.time()
        actions: List[dict] = []

        for rec in self.store.list_stops(enabled_only=True):
            key = str(rec.get("code") or "")
            try:
                self._check_one(rec, actions)
            except Exception as exc:
                self.check_errors += 1
                logger.exception("止损巡检异常 code=%s", key)
                try:
                    self.store.mark_checked(key, "巡检异常: %s" % exc)
                except Exception:
                    pass
                self._alert("error", "stop_check_error",
                            "%s 止损巡检异常，本轮该标的被跳过（其余标的照常）: %s: %s"
                            % (key, type(exc).__name__, exc), code=key)
        return actions

    def _check_one(self, rec: dict, actions: List[dict]) -> None:
        """单个标的的巡检。"""
        from .features import is_stale

        key = str(rec.get("code") or "")
        state = str(rec.get("state") or STATE_WATCHING)

        # 已达最大尝试次数：不再自动重试，但必须保持"可见的失败"
        if state == STATE_NEEDS_MANUAL:
            return

        # 退避未到点：跳过
        next_retry = float(rec.get("next_retry_at") or 0.0)
        if state == STATE_RETRY_PENDING and next_retry > time.time():
            return

        px, px_date = self.price_of(key)
        if not px or px <= 0:
            self._alert("warning", "stop_no_price",
                        "%s 取不到行情价，本轮跳过止损判定（不使用未知价）" % key, code=key)
            self.store.mark_checked(key, "取不到行情价")
            return
        if is_stale(px_date, self._stale_days()):
            self._alert("warning", "stop_stale_price",
                        "%s 行情已过期(%s，超过 %d 天)，跳过止损判定以免用旧价误判"
                        % (key, px_date, self._stale_days()), code=key)
            self.store.mark_checked(key, "行情过期 %s" % px_date)
            return
        self._clear_alert(key, "stop_no_price")
        self._clear_alert(key, "stop_stale_price")

        entry = float(rec.get("entry_price") or 0.0)
        peak = max(float(rec.get("peak_price") or 0.0), px)
        if peak > float(rec.get("peak_price") or 0.0):
            self.store.upsert_stop({"code": key, "peak_price": peak})

        policy = self._policy(str(rec.get("otype") or ""), rec.get("score"))
        feat, skipped = self._gather_features(rec, policy)

        rules = self._rules_for(policy.rule_config)
        decision = rules.check(
            entry_price=entry,
            current_price=px,
            peak_price=peak if peak > 0 else None,
            hold_weeks=self._hold_weeks(rec.get("created_at")),
            **feat
        )

        # ---- 可量化的「逻辑失效」规则（价量类，已机器化）----
        sell_reasons = [str(r[1]) for r in (decision.reasons or [])]
        lg_sum = None
        if logic_enabled(self.cfg):
            entry_date = str(rec.get("entry_date") or
                             (str(rec.get("created_at") or "")[:10]))
            lg = logic_rules.evaluate(
                self.cfg, str(rec.get("otype") or ""), code=key,
                entry_price=entry, current_price=px, entry_date=entry_date,
                features=self.features)
            lg_sum = logic_rules.summarize(lg)
            skipped = list(skipped) + list(lg_sum["skipped"])
            sell_reasons += list(lg_sum["sell_reasons"])
            # 预警类只告警，不清仓（"量价背离"这类不该一刀切卖出）
            if lg_sum["warn_reasons"]:
                self._alert("warning", "logic_warn",
                            "%s 逻辑预警：%s" % (key, "；".join(lg_sum["warn_reasons"])),
                            code=key)
                self.store.log_event("logic_warn", "；".join(lg_sum["warn_reasons"]))
            else:
                self._clear_alert(key, "logic_warn")

        self.feature_skips += len(skipped)

        self.store.mark_checked(key, "；".join(skipped))
        if skipped:
            self._alert("warning", "stop_feature_missing",
                        "%s 有规则因缺数据未参与判定：%s（其余规则照常）"
                        % (key, "；".join(skipped)), code=key)
        else:
            self._clear_alert(key, "stop_feature_missing")

        should_sell = bool(getattr(decision, "should_sell", False)) or bool(
            lg_sum and lg_sum["should_sell"])
        if not should_sell:
            return

        held = int(rec.get("qty") or 0)
        qty = self._qty_to_exit(decision, held)
        if qty <= 0:
            return
        reason = "；".join([r for r in sell_reasons if r]) or "止损规则触发"
        self.triggers += 1
        actions.append(self._attempt_exit(key, qty, reason, reason_short=reason,
                                          state_before=state))

    # ---------- 执行卖出（修正 C3 的核心） ----------
    def _attempt_exit(self, key: str, qty: int, reason: str,
                      reason_short: str = "", state_before: str = "") -> dict:
        rec = self.store.get_stop(key) or {}
        attempts = int(rec.get("exit_attempts") or 0) + 1
        self.store.upsert_stop({"code": key, "state": STATE_EXITING,
                                "exit_attempts": attempts})

        ok = False
        message = ""
        order_id = ""
        try:
            res = self.submit_exit(key, qty, reason) or {}
            ok = bool(res.get("ok"))
            message = str(res.get("message") or "")
            order_id = str(res.get("order_id") or "")
        except BrokerError as exc:
            message = "券商拒绝: %s" % exc
        except Exception as exc:
            message = "卖出异常: %s: %s" % (type(exc).__name__, exc)

        if ok:
            # 仅"确认成功"才解除监控
            self.store.set_stop_enabled(key, False, state=STATE_EXITED)
            self.store.upsert_stop({"code": key, "state": STATE_EXITED,
                                    "next_retry_at": 0.0, "last_error": None})
            self._clear_alert(key, "stop_exit_failed")
            self.store.log_event("stop_exit_ok",
                                 "qty=%d reason=%s order=%s" % (qty, reason_short, order_id))
            return {"code": key, "ok": True, "qty": qty, "attempts": attempts,
                    "message": message, "order_id": order_id}

        # ---- 失败：绝不静默失效（这是修正 C3 的关键分支）----
        if self.on_failure == "disarm":
            self.store.set_stop_enabled(key, False, state=STATE_NEEDS_MANUAL)
            self.store.upsert_stop({"code": key, "state": STATE_NEEDS_MANUAL,
                                    "last_error": message})
            self._alert("critical", "stop_exit_failed",
                        "%s 止损卖出失败且策略为 disarm，监控已停止——**该标的当前无保护**：%s"
                        % (key, message), code=key)
            self.store.log_event("stop_exit_disarmed", message)
            return {"code": key, "ok": False, "qty": qty, "attempts": attempts,
                    "message": message, "disarmed": True}

        if attempts >= self.max_attempts:
            # 有界重试：停止自动重试，但转为**人工可见**的失败，不静默
            self.store.set_stop_enabled(key, False, state=STATE_NEEDS_MANUAL)
            self.store.upsert_stop({"code": key, "state": STATE_NEEDS_MANUAL,
                                    "last_error": message})
            self._alert("critical", "stop_exit_failed",
                        "%s 止损卖出连续失败 %d 次，已停止自动重试，**需人工处理**：%s"
                        % (key, attempts, message), code=key)
            self.store.log_event("stop_exit_needs_manual",
                                 "attempts=%d %s" % (attempts, message))
            return {"code": key, "ok": False, "qty": qty, "attempts": attempts,
                    "message": message, "needs_manual": True}

        wait = attempts * max(0, self.backoff)
        self.store.upsert_stop({"code": key, "state": STATE_RETRY_PENDING,
                                "next_retry_at": time.time() + wait,
                                "last_error": message})
        self._alert("error", "stop_exit_failed",
                    "%s 止损卖出失败（第 %d/%d 次），%d 秒后重试，监控保持开启：%s"
                    % (key, attempts, self.max_attempts, wait, message), code=key)
        self.store.log_event("stop_exit_retry",
                             "attempts=%d wait=%ds %s" % (attempts, wait, message))
        return {"code": key, "ok": False, "qty": qty, "attempts": attempts,
                "message": message, "retry_in": wait}

    # ---------- 后台循环 ----------
    def run_forever(self) -> None:
        logger.info("止损守护启动：每 %ds 巡检一次", self.poll_interval)
        while not self._stop.is_set():
            try:
                fired = self.poll_once()
                for a in fired:
                    logger.info("止损动作: %s", a)
            except Exception:
                logger.exception("止损守护巡检异常")
            self._stop.wait(self.poll_interval)

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self.run_forever,
                                        name="stop-daemon", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=timeout)

    def is_alive(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def status(self) -> dict:
        stops = self.store.list_stops(enabled_only=False)
        by_state = {}
        by_otype = {}
        for r in stops:
            st = str(r.get("state") or "")
            by_state[st] = by_state.get(st, 0) + 1
            ot = str(r.get("otype") or "-")
            by_otype[ot] = by_otype.get(ot, 0) + 1
        return {
            "alive": self.is_alive(),
            "ticks": self.ticks,
            "triggers": self.triggers,
            "check_errors": self.check_errors,
            "feature_skips": self.feature_skips,
            "poll_interval": self.poll_interval,
            "on_exit_failure": self.on_failure,
            "max_exit_attempts": self.max_attempts,
            "features_enabled": self.features is not None,
            "atr_window": self.atr_window,
            "n_stops": len(stops),
            "by_state": by_state,
            "by_otype": by_otype,
            "open_alerts": len(self.store.list_alerts(limit=200, unresolved_only=True)),
        }


if __name__ == "__main__":
    import os
    import sys
    import tempfile

    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from execution.config import load_execution_config, load_risk_config

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    cfg = load_execution_config()

    tmp = os.path.join(tempfile.gettempdir(), "stop_daemon_test.db")
    if os.path.exists(tmp):
        os.remove(tmp)
    store = ExecutionStore(tmp)

    print("=== 止损守护自测 ===")
    prices = {"600519.SH": (1300.0, datetime.now().strftime("%Y-%m-%d"))}
    exits = []

    def price_of(code):
        return prices.get(code, (None, None))

    def submit_exit(code, qty, reason):
        if exits and exits[-1].get("fail"):
            return {"ok": False, "message": "模拟券商拒单"}
        return {"ok": True, "message": "已成交", "order_id": "X1"}

    sd = StopDaemon(cfg, store, price_of, submit_exit, load_risk_config())

    # 1) C4：缺成本价必须拒绝注册
    r = sd.register("600519.SH", 0.0, 100)
    assert r["ok"] is False, "缺 entry_price 必须拒绝注册（修正 C4）"
    print("C4 缺成本价拒绝注册 : PASS（%s）" % r["msg"][:48])

    # 2) 正常注册 + 硬止损触发（-7%）
    r = sd.register("600519.SH", 1400.0, 200)
    assert r["ok"] is True
    prices["600519.SH"] = (1290.0, datetime.now().strftime("%Y-%m-%d"))   # -7.9%
    fired = sd.poll_once()
    assert fired and fired[0]["ok"], "硬止损应触发并卖出成功"
    print("硬止损触发+卖出成功 : PASS（%s）" % fired[0])
    _row = store.get_stop("600519.SH")
    assert _row["state"] == "exited", "state=%r 应为 exited" % _row["state"]
    assert _row["enabled"] == 0, "enabled=%r 应为 0" % _row["enabled"]

    # 3) C3：卖出失败必须保持监控、重试、并告警（绝不静默关闭）
    store.delete_stop("600519.SH")
    sd._alerted.clear()
    sd.register("000001.SZ", 12.0, 500)
    prices["000001.SZ"] = (10.0, datetime.now().strftime("%Y-%m-%d"))     # -16.7%
    exits.clear()
    exits.append({"fail": True})
    fired = sd.poll_once()
    assert fired and not fired[0]["ok"], "本轮应失败"
    st = store.get_stop("000001.SZ")
    assert st["enabled"] == 1, "卖出失败后**必须保持监控**（修正 C3 的核心）"
    assert st["state"] == STATE_RETRY_PENDING
    assert st["exit_attempts"] == 1
    al = [a for a in store.list_alerts(limit=20) if a["kind"] == "stop_exit_failed"]
    assert al, "卖出失败必须产生告警，不得静默"
    print("C3 失败保持监控+告警: PASS（state=%s attempts=%d alerts=%d）"
          % (st["state"], st["exit_attempts"], len(al)))

    # 4) 退避未到点不重试
    n_before = store.get_stop("000001.SZ")["exit_attempts"]
    sd.poll_once()
    assert store.get_stop("000001.SZ")["exit_attempts"] == n_before, "退避期内不得重试"
    print("退避生效            : PASS")

    # 5) 达到最大次数 -> needs_manual 且严重告警（停止重试但不静默）
    store.upsert_stop({"code": "000001.SZ", "next_retry_at": 0.0})
    for _ in range(sd.max_attempts):
        exits.append({"fail": True})
        sd.poll_once()
        store.upsert_stop({"code": "000001.SZ", "next_retry_at": 0.0})
    st = store.get_stop("000001.SZ")
    assert st["state"] == STATE_NEEDS_MANUAL, "超限应转 needs_manual，实际=%s" % st["state"]
    crit = [a for a in store.list_alerts(limit=50)
            if a["kind"] == "stop_exit_failed" and a["level"] == "critical"]
    assert crit, "超限必须有严重告警"
    print("超限转人工+严重告警  : PASS（attempts=%d）" % st["exit_attempts"])

    # 6) 行情过期不判定
    store.delete_stop("600519.SH"); store.delete_stop("000001.SZ")
    sd._alerted.clear()
    sd.register("300750.SZ", 200.0, 100)
    prices["300750.SZ"] = (100.0, "2020-01-01")     # 严重过期
    fired = sd.poll_once()
    assert not fired, "过期行情不得用于止损判定"
    assert any(a["kind"] == "stop_stale_price" for a in store.list_alerts(limit=20))
    print("过期行情跳过并告警  : PASS")

    print("\n状态:", sd.status())
    print("\n自测 PASS ✅")
    os.remove(tmp)
