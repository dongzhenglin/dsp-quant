# -*- coding: utf-8 -*-
r"""data/resource_policy.py — 定时任务的 CPU/内存感知并行策略（★2026-11-18 R370）

本机：Intel Core Ultra 5 125U（12 核 / 14 线程）+ 31.5GB DDR5。
目标：每个定时任务子进程自动拿到**按硬件缩放**的 worker 数，而不是各脚本各写死
（12/8/4/2 混用），避免"14 线程机器上只开 2 个 worker"或"内存不够还硬开 32 进程"。

策略（可被环境变量覆盖，便于 A/B）：
  DSQ_CPU_WORKERS   CPU 密集/进程池：max(2, min(12, logical-2))     → 本机 12
  DSQ_IO_WORKERS    I/O 密集/线程池：max(4, min(16, logical))       → 本机 14
  DSQ_MAX_WORKERS   通用上限：max(cpu, io)                          → 本机 14
  DSQ_RAM_GB        物理内存（GB，探测值）
  OMP/MKL/OPENBLAS/NUMEXPR_NUM_THREADS 设为 cpu_workers（numpy/pandas 不再吃满全部线程）

只写环境变量、不启动线程；任务脚本按需读取。`task_run.child_env()` 会调用 `apply_env()`，
所以**所有**计划任务自动继承（包括任务页手动触发）。
"""
from __future__ import annotations

import ctypes
import os


def _ram_gb() -> float:
    """Windows 物理内存（GB）；其它平台回退 os.sysconf。"""
    try:
        class _MEMSTAT(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
        m = _MEMSTAT()
        m.dwLength = ctypes.sizeof(_MEMSTAT)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):
            return round(m.ullTotalPhys / (1024 ** 3), 1)
    except Exception:
        pass
    try:
        return round(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / (1024 ** 3), 1)
    except Exception:
        return 0.0


def detect() -> dict:
    logical = max(1, int(os.cpu_count() or 8))
    ram = _ram_gb()
    cpu = max(2, min(12, logical - 2))
    io = max(4, min(16, logical))
    proc = max(2, min(8, logical // 2, int(ram // 4) if ram else 8))
    return {"logical": logical, "cpu_workers": cpu, "io_workers": io,
            "proc_workers": proc, "max_workers": max(cpu, io), "ram_gb": ram}


def apply_env(env: dict | None = None) -> dict:
    """把策略写进 env（默认 os.environ）；**不覆盖**显式已有的值。返回探测结果。"""
    p = detect()
    e = os.environ if env is None else env
    e.setdefault("DSQ_CPU_WORKERS", str(p["cpu_workers"]))
    e.setdefault("DSQ_IO_WORKERS", str(p["io_workers"]))
    e.setdefault("DSQ_PROC_WORKERS", str(p["proc_workers"]))
    e.setdefault("DSQ_MAX_WORKERS", str(p["max_workers"]))
    e.setdefault("DSQ_RAM_GB", str(p["ram_gb"]))
    # 数值库线程：跟随**最终** CPU worker 数（显式 DSQ_CPU_WORKERS 覆盖时也一致），
    # 不设的话 numpy/OpenBLAS 会按全部 14 线程抢 CPU（与进程池叠加会超订）
    _cpu = int(e.get("DSQ_CPU_WORKERS") or p["cpu_workers"])
    for k in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
        e.setdefault(k, str(_cpu))
    return p


def describe() -> str:
    p = detect()
    return ("CPU %dT · RAM %.1fG · cpu_workers=%d io_workers=%d proc_workers=%d"
            % (p["logical"], p["ram_gb"], p["cpu_workers"],
               p["io_workers"], p["proc_workers"]))


if __name__ == "__main__":
    print(describe())
