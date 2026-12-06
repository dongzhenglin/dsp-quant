# -*- coding: utf-8 -*-
"""data/exitguard.py — 阻止 `py_mini_racer` 在解释器收尾阶段把进程挂死（★2026-12-03）。

## 病史（本机实测，不是猜测）

`data/backfill_none_bars.py` 在 2026-12-03 08:42 那次日链里：
  · 08:48:45 已经打印「完成：本次新增/覆盖 'none' 行 0」+「复核：完全缺失 0 日」；
  · 但进程**一直不退出**，直到 10:02:30 被 `daily_pipeline.run_step` 按 `timeout=4800s` 强杀，
    整条日链因此白等 **74 分钟**，并被记成「不复权价缺口体检+补齐（超时 >4800.0s）」假失败。

复现（`faulthandler.dump_traceback_later(25)`，2026-12-03 11:0x，两栈同源）：

    File "threading.py", line 1095 in join
    File ".../py_mini_racer/_mini_racer.py", line 368 in _running_event_loop
    File ".../py_mini_racer/_mini_racer.py", line 392 in _make_context
    File ".../py_mini_racer/_mini_racer.py", line 84 in close
    File ".../py_mini_racer/_mini_racer.py", line 91 in __del__

即：`akshare` 间接创建的 `MiniRacer` / `_make_context` 在**解释器收尾阶段**（GC 或 contextmanager
生成器被 close）才执行 `event_loop_thread.join()`；此刻事件循环线程已无法继续跑
`call_soon_threadsafe` 投递的 stop ⇒ **主线程永久阻塞**。这是 py_mini_racer 在 Python 3.13 上的
收尾死锁形态，不是本仓业务代码的 bug。

## 修法（两层，互补）

1. `MiniRacer.__del__` 换 no-op —— 只禁用析构兜底（`close()` 正常路径照旧释放 V8 context）。
2. **收尾硬退出**：包一层 `sys.exit` 记录退出码 + 一个 `atexit` 钩子在**所有正常收尾动作之后**
   调 `os._exit(退出码)`，绕开 `threading._shutdown` / GC 里的库级 join。
   · 正常 `return` → 0；`sys.exit(n)` → n；`sys.exit("msg")` → 1（并把 msg 打到 stderr）；
     未捕获异常 → 1（`sys.excepthook` 里记录）。
   · 为什么必须绕开：死锁发生在**解释器收尾**，而不是业务代码里 —— 任何 `try/finally` 都已经跑完，
     `os._exit` 只跳过"图书馆清理"，不跳过任何业务提交（SQLite 事务在 `commit()` 时已落盘）。

## 用法

在任何**可能间接 import akshare** 的入口脚本顶部调用一次：

    from data.exitguard import install as _install_exitguard
    _install_exitguard()

安装是**幂等**的；`py_mini_racer` 不存在/结构不同时静默跳过 —— 绝不因为"清理钩子装不上"影响主流程。
"""
from __future__ import annotations

import atexit
import os
import sys

_INSTALLED = False
_EXIT_CODE = {"code": 0}


def install() -> str:
    """安装收尾保护。返回一句人话（写日志用；失败也返回原因，不抛）。"""
    global _INSTALLED
    if _INSTALLED:
        return "exitguard: already installed"
    notes = []

    # ── 1) 记录退出码（sys.exit 的所有形态）────────────────────────────────
    try:
        if not getattr(sys.exit, "__dsq_exitguard__", False):
            _orig_exit = sys.exit

            def _exit(code=None):                      # noqa: ANN001
                if code is None:
                    _EXIT_CODE["code"] = 0
                elif isinstance(code, int):
                    _EXIT_CODE["code"] = int(code)
                else:
                    _EXIT_CODE["code"] = 1
                    try:
                        print(str(code), file=sys.stderr, flush=True)
                    except Exception:                  # noqa: BLE001
                        pass
                raise SystemExit(code)

            _exit.__dsq_exitguard__ = True             # type: ignore[attr-defined]
            sys.exit = _exit                            # type: ignore[assignment]
            notes.append("sys.exit 已记录退出码")
    except Exception as e:                             # noqa: BLE001
        notes.append("sys.exit 包装失败：%s" % type(e).__name__)

    # ── 2) 未捕获异常 ⇒ 退出码 1（默认 hook 也要照常打印）──────────────────
    try:
        if not getattr(sys.excepthook, "__dsq_exitguard__", False):
            _orig_hook = sys.excepthook

            def _hook(etype, value, tb):
                _EXIT_CODE["code"] = 1
                return _orig_hook(etype, value, tb)

            _hook.__dsq_exitguard__ = True             # type: ignore[attr-defined]
            sys.excepthook = _hook
            notes.append("excepthook 已记录失败码")
    except Exception as e:                             # noqa: BLE001
        notes.append("excepthook 包装失败：%s" % type(e).__name__)

    # ── 3) 收尾硬退出（注册得早 ⇒ 在 atexit 栈里最后执行）─────────────────
    try:
        def _hard_exit():                              # noqa: ANN202
            try:
                sys.stdout.flush()
                sys.stderr.flush()
            except Exception:                          # noqa: BLE001
                pass
            os._exit(int(_EXIT_CODE.get("code") or 0))

        atexit.register(_hard_exit)
        notes.append("atexit 收尾 os._exit")
    except Exception as e:                             # noqa: BLE001
        notes.append("atexit 注册失败：%s" % type(e).__name__)

    # ── 4) 去掉 MiniRacer 析构里的 join（兜底，正常路径不依赖它）────────────
    try:
        from py_mini_racer import _mini_racer as _mr   # noqa: PLC0415
        cls = getattr(_mr, "MiniRacer", None)
        if cls is not None and cls.__dict__.get("__del__") is not None:
            cls.__del__ = lambda self: None            # noqa: E731
            notes.append("已禁用 MiniRacer.__del__")
    except Exception:                                  # noqa: BLE001
        pass

    _INSTALLED = True
    return "exitguard: " + "；".join(notes or ["无操作"])
