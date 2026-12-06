# -*- coding: utf-8 -*-
"""data/manual_update_worker.py — 手动全域更新 worker v2（由 manual_update.start() 后台启动）

★v2（2026-08-10 网络卡死教训）：
  1. 单实例锁（O_EXCL pid 文件 + 竞态保守退出）
  2. sys.stdout/stderr 重定向到时间戳日志（子进程 run_step 的 print 全部落日志）
  3. ★日线增量双通道：Tushare 主源（300s 超时）→ 失败即回退 a-stock-data 腾讯批量，其余本地步骤照跑
     —— 手动更新不因外部网络卡死。
     ★2026-10-04 A5 修复（审计 §2 MEDIUM-11）：本条原写「baostock 网络预检」，但
     (a) baostock 兜底已于 2026-09-14 移除（见下方 s2b），(b) 实现 `_net_probe()` 定义后
     **从未被调用**、`done.net_ok` 恒为 null —— 是"承诺了却没做"的死代码。
     按任务书要求**删掉死代码并订正本文档**，不留假承诺（仓内无任何 net_ok 消费者，
     实测 grep 全工作区仅本文件两处 + 审计报告）。
  4. 步骤级容错：单步失败记录不中断，done 状态含 summary

流程：7z→parquet → [网络预检] 日线增量 → 健康巡检 → 竞价信号 → 机会扫描 → Pitch → 看板刷新
"""
import json
import os
import subprocess
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
LOGS = BASE / "logs"
PY = sys.executable
try:                                     # 仓库自带 Python 优先（系统 Python 无 numpy/pandas 时子步骤会全崩产出全空）
    sys.path.insert(0, str(BASE))
    from data.py_runtime import repo_python
    PY = repo_python()
except Exception:
    pass



def _pid_alive(pid: int) -> bool:
    if not pid:
        return False
    try:
        import psutil
        return psutil.pid_exists(int(pid))
    except Exception:
        return False


# ★2026-10-04 A5 修复（审计 §2 MEDIUM-11）：这里原有一个 `_net_probe()`（跑
#   `incremental_daily.py --limit 1` 做 baostock 预检），但它的**唯一引用就是它自己的定义**
#   （实测 grep：全工作区只有本文件 :43/:120/:372 三处提到 net_ok 相关名），
#   而 baostock 兜底已在 2026-09-14 被 a-stock-data 腾讯批量替代 ⇒ 纯死代码。
#   保留一个"承诺了却从不执行"的网络预检，比删掉它更有害：done.net_ok 恒 null 会被
#   当成"网络状态正常"的证据。故删除，并把 docstring 第 3 条改成真实的双通道描述。


def run(ts: str):
    # ---- 单实例锁（O_EXCL + 竞态保守退出）----
    pidfile = LOGS / f"mu_worker_{ts}.pid"
    try:
        fd = os.open(str(pidfile), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.write(fd, str(os.getpid()).encode())
        os.close(fd)
    except FileExistsError:
        other = None
        for _ in range(5):
            try:
                other = int(Path(pidfile).read_text(encoding="utf-8").strip())
                break
            except Exception:
                time.sleep(0.3)
        sys.exit(0)   # 同 ts 只能一个 worker（读不到也保守退出）

    st = {"status": "running", "ts": ts, "pid": os.getpid(),
          "started_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
    (LOGS / f"manual_update_{ts}.json").write_text(
        json.dumps(st, ensure_ascii=False), encoding="utf-8")
    logf = LOGS / f"manual_update_{ts}.log"

    # ---- stdout 重定向到日志（run_step 的 print 全部落日志）----
    log_handle = open(logf, "w", encoding="utf-8")
    old_out, old_err = sys.stdout, sys.stderr
    sys.stdout = sys.stderr = log_handle

    # 复用 daily_pipeline 的步骤工具
    sys.path.insert(0, str(BASE))
    import data.daily_pipeline as dp
    from datetime import datetime as _dt, timedelta as _td

    failed_steps = []
    summary = []
    _fns = {}          # ★2026-11-17：name -> 可补跑的调用（失败步骤收尾自动补跑一次）

    def step(name, fn, timeout_note=""):
        _fns[name] = fn
        print(f"▶ {name} ...")
        t0 = time.time()
        try:
            _r = fn()
            if _r is False:      # 子步骤显式返回失败 → 不能再记 ✓
                raise RuntimeError("子步骤返回失败（见上方 run_step 输出）")
            print(f"  ✓ {name} 完成 ({time.time()-t0:.0f}s)")
            summary.append(f"{name}: ✓")
        except Exception as e:
            print(f"  ✗ {name} 失败: {str(e)[:120]} ({time.time()-t0:.0f}s)")
            failed_steps.append(name)
            summary.append(f"{name}: ✗ {str(e)[:60]}")

    try:
        print(f"=== 手动全域更新 {ts} 启动（{st['started_at']}）===")

        # 1) 分钟 7z 增量 → parquet（本地）
        def s1():
            return dp.run_step("分钟 7z 增量 → parquet",
                        [PY, str(BASE / "data" / "convert_7z_to_parquet.py")], timeout=3600)
        step("分钟 7z 增量 → parquet", s1)

        # 2) 日线增量 ★2026-08-10 双通道：Tushare 优先（秒级）→ 失败回退 a-stock-data 腾讯批量
        #   （★2026-10-04 A5：原注释写「baostock 预检兜底（35s/1 只）」，那是 2026-09-14 之前的
        #    旧实现；现在已经没有 baostock 预检，见上方 _net_probe 删除处的说明。）
        #   ★2026-09-15 顺序调整：日线增量上移到分钟步骤之前（分钟回填/分钟因子的股票池与
        #   preclose 取自 bars.db 当日，先补齐日线才不漏当日）
        tushare_ok = False
        tushare_state = "failed"          # ★2026-11-18：区分「未接入」与「真失败」，别把设计内跳过写成失败
        # ★#336 修复：这里原有一个 `net_ok = None`（只在 baostock 兜底分支赋值，Tushare 成功时
        #   未定义 → done 构造 UnboundLocalError → 误标 failed）。★A5（2026-10-04）：该字段
        #   恒为 null 且无任何消费者（grep 全工作区），随 `_net_probe` 死代码一并删除，
        #   不再往 done JSON 里写假字段。
        try:
            r = subprocess.run(
                [PY, "-X", "utf8", str(BASE / "data" / "incremental_daily_tushare.py")],
                capture_output=True, text=True, timeout=300, encoding="utf-8", errors="replace")
            _out = (r.stdout or "")
            # ★2026-11-18：没配 token 时脚本以「未配置 Tushare token … → 跳过」+ rc=0 自报未接入。
            #   这是**设计内**（缺省表示未接入该源），不是失败；原实现一律打「⚠ 失败」误导排查。
            from data import tushare_status as _ts
            tushare_state = _ts.classify(_out, r.returncode)
            tushare_ok = tushare_state == "ok"
            print(f"  日线增量(Tushare): {_out.strip().splitlines()[-1] if _out.strip() else '无输出'}")
        except subprocess.TimeoutExpired:
            tushare_state = "failed"
            print("  ⚠ Tushare 日线增量超时")
        except Exception:                                              # noqa: BLE001
            tushare_state = "failed"
        if tushare_ok:
            summary.append("日线增量: Tushare 秒级完成")
        else:
            # ★2026-09-14：回退 a-stock-data 腾讯批量增量（2 并发），不再做 baostock 全市场兜底。
            if tushare_state == "not-configured":
                print("  ⇉ 日线增量(Tushare) 未接入（未配置 token，设计内跳过）→ 回退 a-stock-data 腾讯批量增量（2 并发）")
                summary.append("日线增量: Tushare 未接入（跳过，设计内）")
            else:
                print("  ⚠ Tushare 日线增量失败 → 回退 a-stock-data 腾讯批量增量（2 并发）")
                summary.append("日线增量: Tushare 失败 → 腾讯批量")

            def s2b():
                return dp.run_step("日线增量（a-stock-data 腾讯批量）",
                                   [PY, "-X", "utf8",
                                    str(BASE / "data" / "incremental_daily_astock.py"),
                                    "--workers", "2"], timeout=600)
            step("日线增量（a-stock-data 腾讯批量）", s2b)

        # 2.1) ★2026-09-29 平均股价（「大盘」页 /market）；★2026-09-30 全A 展示口径＝同花顺 830000
        #   与 daily_pipeline 同步补链：门户「触发完整数据管道」后大盘页也应立刻更新，
        #   否则该页长期停在旧读数。① 补齐不复权缺口（幂等）② 增量构建本地口径（~3s）③ 同步 830000。
        def s2p():
            return dp.run_step("不复权价缺口体检+补齐",
                               [PY, "-X", "utf8",
                                str(BASE / "data" / "backfill_none_bars.py")], timeout=2400)
        step("不复权价缺口体检+补齐", s2p)

        # 2.1.0) ★2026-10-01 同花顺行业池刷新（「大盘」/market 与「资金」/moneyflow 的**行业真源**）
        #   与 daily_pipeline 同步补链：门户「触发完整数据管道」后两页的行业维度也应是新的
        #   （881 行业 90 + 884 细分行业 230）。--allow-missing：拉不到时保留上一版池、不阻断整链。
        def s2p2():
            return dp.run_step("同花顺行业池刷新（大盘/资金页行业真源）",
                               [PY, "-X", "utf8",
                                str(BASE / "scripts" / "build_ths_sector_pool.py"),
                                "--refresh", "--allow-missing"], timeout=1200)
        step("同花顺行业池刷新（大盘/资金页行业真源）", s2p2)

        # 2.1.0) ★2026-11-28 通达信 880003（大盘页全A 主口径；终端日线文件存在时才入库）
        def s2tdx():
            return dp.run_step("通达信 880003（A股平均股价）同步",
                               [PY, "-X", "utf8",
                                str(BASE / "data" / "ingest_tdx_avg_price.py"),
                                "--allow-missing"], timeout=300)
        step("通达信 880003（A股平均股价）同步", s2tdx)

        # 2.1.0a) ★2026-11-30 7709 收盘更新（终端没下载时 .day 会滞后；软步骤）
        def s2tdx2():
            return dp.run_step("880003 收盘更新（通达信 7709）",
                               [PY, "-X", "utf8",
                                str(BASE / "data" / "update_tdx_avg_price.py"), "--json"],
                               timeout=120, soft=True)
        step("880003 收盘更新（通达信 7709）", s2tdx2)

        def s2q():
            return dp.run_step("平均股价（大盘页：本地对照列 + 行业板块）",
                               [PY, "-X", "utf8",
                                str(BASE / "data" / "build_avg_price.py")], timeout=600)
        step("平均股价（大盘页：本地对照列 + 行业板块）", s2q)

        # 2.1.0b) ★2026-10-01 平均股价历史扩展（free-stockdb，2000 起）——与 daily_pipeline 同步补链。
        #   幂等：扩展段已存在秒退；free-stockdb 服务未启动时跳过并按成功退出；全量重算清空后自动补回。
        def s2qx():
            return dp.run_step("平均股价历史扩展（free-stockdb 2000 起）",
                               [PY, "-X", "utf8",
                                str(BASE / "data" / "build_avg_price_ext.py")], timeout=900)
        step("平均股价历史扩展（free-stockdb 2000 起）", s2qx)

        # 2.1.1) ★2026-09-30 同花顺 830000 同步（与 daily_pipeline 同步补链；无导出文件时跳过）
        def s2q2():
            return dp.run_step("同花顺 830000（A股平均股价）同步",
                               [PY, "-X", "utf8",
                                str(BASE / "data" / "ingest_ths_avg_price.py"),
                                "--allow-missing"], timeout=300)
        step("同花顺 830000（A股平均股价）同步", s2q2)

        # 2.2) ★2026-09-30 资金流向看板（「资金」页 /moneyflow）
        #   与 daily_pipeline 同步补链：门户「触发完整数据管道」后资金页也应立刻更新。
        #   ① 个股资金流日更（新浪，幂等）② 聚合看板（净占比需成交额，故必须在日线增量之后）
        #   ③ build_moneyflow 内部还会抓一次东财板块五档快照（失败不阻断）。
        def s2m():
            return dp.run_step("个股资金流日更",
                               [PY, "-X", "utf8",
                                str(BASE / "data" / "migration" / "p11_moneyflow.py")], timeout=5400)
        step("个股资金流日更", s2m)

        def s2n():
            return dp.run_step("资金流向看板（资金页）",
                               [PY, "-X", "utf8",
                                str(BASE / "data" / "build_moneyflow.py")], timeout=1800)
        step("资金流向看板（资金页）", s2n)

        # 2.4) ★2026-09-15 分钟数据独立源回填（供应商当日未交付 → 决策链「分钟数据」「竞价信号」
        #   两环节共同根因；用 a-stock-data 源腾讯分钟K/新浪 1m 补齐缺口日，幂等）
        def s2c():
            return dp.run_step("分钟数据回填（a-stock-data 源）",
                        [PY, "-X", "utf8", str(BASE / "data" / "minute_backfill_astock.py"),
                         "--workers", "12"], timeout=3600)
        step("分钟数据回填（a-stock-data 源）", s2c)

        # 2.5) ★2026-09-14 补链：分钟因子产物（5m/1m，供决策链「分钟数据」环节）
        def s1b():
            return dp.run_step("分钟因子产物（5m/1m）",
                        [PY, "-X", "utf8", str(BASE / "data" / "build_minute_factors.py"),
                         "--days", "5"], timeout=900)
        step("分钟因子产物（5m/1m）", s1b)

        # 2.6) ★2026-09-15 补链：基准指数日线刷新（决策链「择时趋势」的数据源）
        #   bars.db SH.000300 每日刷新，择时红绿灯才用得到最新收盘；原仅 daily_pipeline 调用
        #   → 门户「触发完整数据管道」后指数仍停在昨天（实测 asof 卡在 09-14）。
        def s2d():
            return dp.run_step("沪深300指数刷新",
                        [PY, "-X", "utf8", str(BASE / "data" / "fetch_index_daily.py"),
                         "--days", "20"], timeout=300)
        step("沪深300指数刷新", s2d)
        # 2.6b) ★★R60 补链：两个**页面缓存**（拥挤度 / 宽度+温度）—— 此前只有 18:30 链跑：
        #   实测门户按钮产出里没有 data/cache/crowding 与 data/cache/sentiment 的新鲜产物
        #   （R58 差异表记为 gap；R59 逐条证伪时发现「门户链有旁路」是我编的理由）。
        #   ★两者都是本地兜底缓存（实测 rc=0、67s / 20s），补进来后按钮才兑现「完整数据管道」。
        def s2e():
            return dp.run_step("市场拥挤度（本地兜底）",
                        [PY, "-X", "utf8", str(BASE / "scripts" / "build_crowding_cache.py")], timeout=600)
        step("市场拥挤度（本地兜底）", s2e)

        def s2f():
            return dp.run_step("市场宽度+温度（本地兜底）",
                        [PY, "-X", "utf8", str(BASE / "scripts" / "build_sentiment_cache.py")], timeout=600)
        step("市场宽度+温度（本地兜底）", s2f)
        # 2.6c) ★★R62 补链：组合风险体检 + 实盘止损检查 —— R59/R61 实测门户链**确实没有**这两个功能
        #   （R61 证明 risk/stop_monitor.py 是「止损条件检测器」，与 position_monitor 的「组合风险体检」不是一回事）。
        def s2g():
            return dp.run_step("组合风控（集中度/行业上限）",
                        [PY, "-X", "utf8", str(BASE / "risk" / "position_monitor.py")], timeout=600)
        step("组合风控（集中度/行业上限）", s2g)

        def s2h():
            return dp.run_step("实盘止损扫描",
                        [PY, "-X", "utf8", str(BASE / "risk" / "position_stop_check.py")], timeout=600)
        step("实盘止损扫描", s2h)

        # 2.6d) ★R335 同步（2026-10-09）：模拟盘双轨（配置轨 vs 优选轨）——
        #   与 `data/daily_pipeline.py:499-510` **齐步**（parity 守卫
        #   `validation/test_chain_step_parity.py::B1` 要求两条平行链的脚本集差异必须显式登记；
        #   本步是**产物生产者**（`logs/sim_tracks*.json`），门户状态条直接按它判新鲜度
        #   ⇒ 取「齐步」而非「登记为差异」，否则门户按钮点完那项仍停在旧日期）。
        #   月频产物 ⇒ `--skip-if-fresh` 每自然月只重算一次（全历史逐期重算约 14 分钟），
        #   其余交易日秒级跳过；soft 步骤：失败/超时**只告警**（与 `data/daily_pipeline.py:181-182`
        #   同口径），不让整条手动更新链判失败 —— 真滞后仍由 `deck/system_live.py`（月频阈值）如实标出。
        def s2i():
            ok = dp.run_step("模拟盘双轨（月度）",
                        [PY, "-X", "utf8", str(BASE / "strategy" / "sim_tracks.py"),
                         "--skip-if-fresh"], timeout=2400, soft=True)
            if not ok:
                print("  ⚠ 模拟盘双轨（月度）未成功（soft 步骤：只告警，见上方 run_step 输出）")
            return True
        step("模拟盘双轨（月度）", s2i)



        # 2.7) ★2026-09-15 补链：择时红绿灯（均线金叉6/12 → 仓位档 dynamic_regime.json）
        #   原仅 daily_pipeline / dev_auto 调用 → 门户手动链不产，面板长期停在旧读数。
        def s2e():
            return dp.run_step("择时红绿灯（均线金叉6/12）",
                        [PY, "-X", "utf8", str(BASE / "data" / "traffic_light.py")], timeout=300)
        step("择时红绿灯（均线金叉6/12）", s2e)

        # 2.8) ★2026-09-15 补链：五福轮动缓存（门户摆件 + 弱市防守卡数据源）
        #   原仅 after_close_scan（17:35 任务，本机从未注册）调用 → 门户「五福轮动」停在旧日期。
        #   --skip-if-fresh：已有当日缓存则秒级跳过。
        def s2f():
            return dp.run_step("五福轮动缓存",
                        [PY, "-X", "utf8", str(BASE / "scripts" / "build_wufu_cache.py"),
                         "--skip-if-fresh"], timeout=900)
        step("五福轮动缓存", s2f)

        # 2.9) ★2026-10-06 P-F-14 补链：ETF 映射（决策页「ETF 映射」Tab 数据源 output/etf_map.json）
        #   原脚本只能人工跑 ⇒ 页面数据停在旧日期（有源无管道）；--skip-if-fresh 幂等秒跳。
        def s2f2():
            return dp.run_step("ETF 映射（策略暴露 → ETF 配置）",
                        [PY, "-X", "utf8", str(BASE / "etf" / "etf_map.py"), "--skip-if-fresh"], timeout=1800)
        step("ETF 映射（策略暴露 → ETF 配置）", s2f2)

        # 3) 健康巡检（本地）
        #   ★2026-10-04 A5 修复（审计 §2 MEDIUM-11）：`dp.health_check()` 有明确返回值
        #   （daily_pipeline.py:139 `return dup == 0 and bs == 0`，即"重复行 / baostock 格式残留"），
        #   旧 s3 没 return ⇒ `step()`（本文件 :98）拿到 None、不触发失败判定 ⇒
        #   巡检发现 N 行重复也记 ✓。必须把结论接出去。
        def s3():
            return dp.health_check()
        step("数据健康巡检", s3)

        # 4) 竞价强度信号（近 3 月动态区间，本地）
        _now = _dt.now()
        _start = (_now - _td(days=95)).strftime("%Y-%m")
        _end = _now.strftime("%Y-%m")
        def s4():
            return dp.run_step("竞价强度信号",
                        [PY, str(BASE / "factors" / "opportunities" / "auction_strength.py"),
                         "--start", _start, "--end", _end], timeout=1500)
        step(f"竞价强度信号（{_start}~{_end}）", s4)

        # 5) 机会扫描 + Pitch（本地）
        def s5():
            return dp.run_step("机会扫描 --pitch",
                        [PY, "-X", "utf8", str(BASE / "factors" / "opportunities" / "scan.py"),
                         "--pitch"], timeout=1500)
        step("机会扫描 --pitch", s5)

        def s6():
            return dp.run_step("Pitch v2 Deck",
                        [PY, str(BASE / "factors" / "opportunities" / "pitch_v2.py")], timeout=1500)
        step("Pitch v2 Deck", s6)

        # 6.1) ★2026-09-15 补链：科技线 Pitch v3（决策链「Pitch 短线」环节唯一生产者）
        #   原仅 daily_pipeline 调用 → 从门户「触发完整数据管道」时该环节永远滞后一天。
        def s61():
            return dp.run_step("科技线 Pitch v3",
                        [PY, "-X", "utf8", str(BASE / "factors" / "opportunities" / "tech_pitch_v3.py")], timeout=1800)
        step("科技线 Pitch v3", s61)

        # 6.2) ★#351 三层池（观察/候选/决策）——补全手动更新管道（原缺这三步导致观察池/择时/信号永远滞后）
        def s62():
            return dp.run_step("三层池（观察/候选/决策）",
                        [PY, "-X", "utf8", str(BASE / "strategy" / "pool_layers.py")], timeout=1800)
        step("三层池（观察/候选/决策）", s62)

        # 6.3) ★#351 今日信号（择时/审计）
        def s63():
            return dp.run_step("今日信号（择时/审计）",
                        [PY, "-X", "utf8", str(BASE / "report" / "daily_signal.py")], timeout=1800)
        step("今日信号（择时/审计）", s63)

        # 6.35) ★2026-09-14 补链：自动日报（/report 页 + /api/daily_report 数据源）
        def s63b():
            return dp.run_step("自动日报",
                        [PY, "-X", "utf8", str(BASE / "data" / "daily_report_auto.py")], timeout=600)
        step("自动日报", s63b)

        # 6.4) ★#351 新择时系统（适合买入判断）
        def s64():
            return dp.run_step("新择时系统（适合买入判断）",
                        [PY, "-X", "utf8", str(BASE / "factors" / "policy" / "timing_system.py")], timeout=300)
        step("新择时系统（适合买入判断）", s64)

        # 6.5) ★F4 远期收益池更新（Pitch 后实时刷新 T+1/5/20/60）
        #   ★2026-09-13：去掉 --update（仅更新），改走默认路径——默认会「先吸收最新 pitch_v2
        #   入池 → 再更新远期收益」；否则池文件不存在时 --update 直接"空池"返回，
        #   logs/pitch_track_pool_*.json 永远建不出来（手动链同样漏产出的根因）。
        def s65():
            return dp.run_step("远期收益池更新",
                        [PY, str(BASE / "factors" / "opportunities" / "pitch_track.py")], timeout=600)
        step("远期收益池更新", s65)

        # 6.55) ★2026-09-13 补链：Beneish M-Score 报告（R6 风控红旗数据源 logs/beneish_report.json）
        #   原不进任何管道 → 系统状态「beneish 滞后」，scan 的 R6 红旗也拿不到等级
        def s655():
            return dp.run_step("Beneish 财务操纵扫描",
                        [PY, "-X", "utf8", str(BASE / "risk" / "beneish.py"), "--scan"], timeout=600)
        step("Beneish 财务操纵扫描", s655)

        # 6.57) ★2026-09-13 补链：因子归因库 + unified.db（推荐质量/数据资产页数据源）
        #   ★2026-10-09（R334）：unified 步 timeout 与 daily_pipeline.py:521 同口径 600→1200
        #   （实测一次完整建成 769s；手工人只需按同一步超时口径，不能比日链更紧）
        def s657():
            return dp.run_step("因子归因库（推荐质量）",
                        [PY, "-X", "utf8", str(BASE / "data" / "build_factor_pitch_db.py")], timeout=300)
        step("因子归因库（推荐质量）", s657)

        def s658():
            return dp.run_step("统一查询库 unified.db",
                        [PY, "-X", "utf8", str(BASE / "data" / "build_unified_db.py")], timeout=1200)
        step("统一查询库 unified.db", s658)

        # 6.56) ★2026-09-13 补链：因子池报告（report/factor_pool_report.json）
        #   lifecycle 的抓取依赖外部 EPU 源（本机不可达），故单独一步只出报告，抓取失败不影响
        def s656():
            return dp.run_step("因子池报告",
                        [PY, "-X", "utf8", str(BASE / "factors" / "pool" / "lifecycle.py"),
                         "--report"], timeout=300)
        step("因子池报告", s656)

        # 6.6) ★F1 止损监测（待处理面板数据源）
        def s66():
            return dp.run_step("止损监测",
                        [PY, str(BASE / "risk" / "stop_monitor.py")], timeout=600)
        step("止损监测", s66)

        # 6.61) ★2026-09-15 补链：实盘止盈扫描（决策链「止盈引擎」环节唯一生产者）
        #   原仅 daily_pipeline 且有持仓才跑 → 门户手动更新链完全不产，该环节必滞后。
        #   ok_exit=(0,1)：take_profit_check 有止盈告警时返回 1（业务语义，非失败）。
        def s661():
            return dp.run_step("实盘止盈扫描",
                        [PY, str(BASE / "risk" / "take_profit_check.py")], timeout=600, ok_exit=(0, 1))
        step("实盘止盈扫描", s661)

        # 6.62) ★2026-09-15 补链：全市场风控地图（决策链「风控」环节唯一生产者）
        #   原仅 dev_auto 调用 → 不跑 dev_auto 时 logs/stock_risk_map_*.json 停更，
        #   决策链「风控」永久滞后；scan 的 R6 红旗与 pitch_v2 风险清单都消费它。
        def s662():
            return dp.run_step("全市场风控地图",
                        [PY, "-X", "utf8", str(BASE / "risk" / "stock_risk.py"), "--scan"], timeout=1800)
        step("全市场风控地图", s662)

        # 6.7) ★2026-08-14 时间戳文件归档（logs/output 旧版本移入桌面垃圾桶，保留最新 N 份）
        #       原机制仅 dev_auto 调用；手动更新链补齐，避免日志目录长期累积拖慢 glob
        def s67():
            return dp.run_step("时间戳文件归档",
                        [PY, str(BASE / "data" / "logs_archive.py")], timeout=300)
        step("时间戳文件归档", s67)

        print(f"=== 管道完成（失败步骤: {failed_steps if failed_steps else '无'}）===")
        # ★2026-11-17：失败步骤**收尾自动补跑一次**。
        #   动机：2026-11-17 19:03 那轮「更新全域数据」里 `资金流向看板（资金页）` 因
        #   `moneyflow_board.db` 被云盘变占位（disk I/O error）失败一次，之后云盘恢复、数据重建成功，
        #   但 done.json 永远停在 `done_with_issues / failed_steps=[…]`，门户一直显示"上次更新失败"。
        #   瞬时故障（云盘占位、盘面争用、临时锁）本来就该"补跑一次再定性"；补跑仍失败才如实记 ✗。
        if failed_steps:
            print(f"=== 自动补跑失败步骤（{len(failed_steps)} 个）===")
            log_handle.flush()
            for name in list(failed_steps):
                fn = _fns.get(name)
                if fn is None:
                    continue
                print(f"↻ 补跑 {name} ...")
                _t0 = time.time()
                try:
                    _r = fn()
                    if _r is False:
                        raise RuntimeError("补跑仍返回失败")
                    print(f"  ✓ {name} 补跑成功 ({time.time()-_t0:.0f}s)")
                    failed_steps.remove(name)
                    summary[:] = [(f"{name}: ✓（自动补跑成功）" if s.startswith(name + ": ✗") else s)
                                  for s in summary]
                except Exception as e:                             # noqa: BLE001
                    print(f"  ✗ {name} 补跑仍失败: {str(e)[:120]} ({time.time()-_t0:.0f}s)")
            print(f"=== 补跑结束（剩余失败: {failed_steps if failed_steps else '无'}）===")
        log_handle.flush()

        done = {"status": "done" if not failed_steps else "done_with_issues",
                "ts": ts, "pid": os.getpid(),
                "started_at": st["started_at"],
                "finished_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "summary": summary,
                "failed_steps": failed_steps,
                "log": logf.name}
    except Exception as e:
        traceback.print_exc()
        done = {"status": "failed", "ts": ts, "pid": os.getpid(), "error": str(e)[:200],
                "started_at": st["started_at"],
                "finished_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "summary": summary, "failed_steps": failed_steps, "log": logf.name}

    sys.stdout, sys.stderr = old_out, old_err
    log_handle.close()
    (LOGS / f"manual_update_{ts}_done.json").write_text(
        json.dumps(done, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    ts = sys.argv[1] if len(sys.argv) > 1 else datetime.now().strftime("%Y%m%d_%H%M%S")
    run(ts)
