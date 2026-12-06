# -*- coding: utf-8 -*-
"""data/fetcher_free_stockdb.py — free-stockdb 本地行情引擎接入层

上游：https://github.com/hello245m/free-stockdb（MIT）
      发行包 vendor/free-stockdb/（stockdb.exe 服务 + 数据更新.exe 同步器 + pybao/ Python SDK）
      数据    vendor/free-stockdb/data/（LevelDB 时序库，Zstd 压缩，含复权因子）

定位：**本工作区的第二个本地行情底座**——与既有 `data/cache/bars.db` 并列，互为校验。
      free-stockdb 自己带增量同步与 SHA-256 校验，只下载缺失文件；查询走本机 127.0.0.1:7899，
      不占远程配额。日/周/月/1·5·15·30 分钟 K 线 + tick，另内置 39 指标与板块映射。

服务与同步（本模块只查询，不代跑）：
    同步数据：在 vendor/free-stockdb 下双击/运行 `数据更新.exe`（可反复运行直到完全同步）
    启动服务：运行 `stockdb.exe`（读取 stockdb.conf，监听 127.0.0.1:7899，数据就绪后即可查询）

配置（config/params.yaml → data.free_stockdb，缺省见 DEFAULT_CONFIG，缺失不崩溃）：
    enabled / host / port / snapshot_dir / history_start / codes / frequencies

用法：
    python data/fetcher_free_stockdb.py --status     # 数据体量 + 服务状态（不取数）
    python data/fetcher_free_stockdb.py --coverage   # 逐标的/周期首末日期与行数（需服务在线）
    python data/fetcher_free_stockdb.py --snapshot   # 覆盖度快照落盘
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import time
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
VENDOR = BASE / "vendor" / "free-stockdb"
PYBAO = VENDOR / "pybao"
DATA = VENDOR / "data"
UPDATER = VENDOR / "数据更新.exe"
SERVER = VENDOR / "stockdb.exe"

DEFAULT_CONFIG = {
    "enabled": True,
    "host": "127.0.0.1",
    "port": 7899,
    "snapshot_dir": "data/cache/free_stockdb",
    "history_start": "20000101",
    "codes": ["600519", "000001", "000300", "510300"],
    "frequencies": ["1d", "1w", "1M"],
}


def load_config() -> dict:
    """Read data.free_stockdb from params.yaml; fall back to defaults on any error."""
    config = dict(DEFAULT_CONFIG)
    try:
        import yaml

        params = yaml.safe_load((BASE / "config" / "params.yaml").read_text(encoding="utf-8")) or {}
        section = (params.get("data") or {}).get("free_stockdb") or {}
        for key, value in section.items():
            if value is not None:
                config[key] = value
    except Exception as exc:                                  # 缺配置不崩溃
        print(f"[warn] 读取 params.yaml 失败，用缺省配置: {str(exc)[:80]}")
    return config


def store_stats() -> dict:
    """Local data store size, without needing the server."""
    if not DATA.is_dir():
        return {"exists": False, "files": 0, "mb": 0.0, "partial": 0, "partial_mb": 0.0}
    files = [p for p in DATA.rglob("*") if p.is_file()]
    parts = [p for p in files if p.suffix == ".part"]
    total = sum(p.stat().st_size for p in files)
    return {"exists": True, "files": len(files), "mb": round(total / 1024 ** 2, 1),
            "partial": len(parts), "partial_mb": round(sum(p.stat().st_size for p in parts) / 1024 ** 2, 1),
            "latest_write": max((p.stat().st_mtime for p in files), default=0)}


def server_up(config: dict) -> bool:
    try:
        with socket.create_connection((config.get("host", "127.0.0.1"), int(config.get("port", 7899)),),
                                      timeout=1.0):
            return True
    except OSError:
        return False


def client(config: dict):
    """Import and initialise the bundled Python SDK (needs the local server running)."""
    if not PYBAO.is_dir():
        raise RuntimeError(f"未找到 free-stockdb Python SDK：{PYBAO}（安装见 docs/free-stockdb接入说明.md）")
    path = str(PYBAO)
    if path not in sys.path:
        sys.path.insert(0, path)
    import stock_sdk                                      # noqa: PLC0415

    stock_sdk.init(host=config.get("host", "127.0.0.1"), port=int(config.get("port", 7899)), warm=False)
    return stock_sdk


def _date_range(frame) -> tuple[str, str]:
    if hasattr(frame, "columns") and len(frame) > 0:
        col = next((c for c in frame.columns
                    if str(c).lower() in ("date", "datetime", "day", "time", "日期", "时间")), frame.columns[0])
        return str(frame[col].iloc[0]), str(frame[col].iloc[-1])
    return "", ""


def coverage(config: dict, codes=None, frequencies=None, end: str = None) -> list[dict]:
    """First/last bar and row count per code and frequency. Requires the server."""
    sdk = client(config)
    codes = codes or config.get("codes") or []
    frequencies = frequencies or config.get("frequencies") or ["1d"]
    start = str(config.get("history_start", "20000101"))
    end = end or datetime.now().strftime("%Y%m%d")
    rows = []
    for code in codes:
        for freq in frequencies:
            try:
                frame = sdk.rd.get_data(code=code, start=start, end=end, frequency=freq, as_df=True)
                n = len(frame)
                first, last = _date_range(frame)
                rows.append({"code": code, "frequency": freq, "rows": n,
                             "first": first, "last": last, "verdict": "OK" if n else "EMPTY"})
            except Exception as exc:                      # noqa: BLE001
                rows.append({"code": code, "frequency": freq, "rows": None, "first": "", "last": "",
                             "verdict": "FAIL", "error": f"{type(exc).__name__}: {str(exc)[:120]}"})
    return rows


def summarize(rows: list[dict], stats: dict, config: dict) -> str:
    lines = [f"# free-stockdb 本地行情库覆盖度 · {datetime.now():%Y-%m-%d %H:%M:%S}", "",
             f"数据目录：{DATA}（{stats.get('mb', 0)} MB，{stats.get('files', 0)} 文件，"
             f"其中未完成 {stats.get('partial', 0)} 个 / {stats.get('partial_mb', 0)} MB）",
             f"查询窗口：{config.get('history_start')} → {datetime.now():%Y%m%d}", "",
             "| 代码 | 周期 | 行数 | 首日 | 末日 | 状态 |", "|---|---|---:|---|---|---|"]
    for r in rows:
        lines.append(f"| {r['code']} | {r['frequency']} | {r['rows']} | {r['first']} | {r['last']} | {r['verdict']} |")
    lines.append("")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="free-stockdb 本地行情库接入层")
    parser.add_argument("--status", action="store_true", help="数据体量 + 服务状态")
    parser.add_argument("--coverage", action="store_true", help="逐标的/周期覆盖度（需服务在线）")
    parser.add_argument("--snapshot", action="store_true", help="覆盖度快照落盘")
    args = parser.parse_args()

    config = load_config()
    stats = store_stats()
    up = server_up(config)

    if args.status or not (args.coverage or args.snapshot):
        print(f"vendor   : {VENDOR}")
        print(f"data     : {DATA}")
        print(f"数据体量 : {stats.get('mb', 0)} MB / {stats.get('files', 0)} 文件"
              f"（未完成 {stats.get('partial', 0)} 个）")
        if stats.get("latest_write"):
            print(f"最近写入 : {datetime.fromtimestamp(stats['latest_write']):%Y-%m-%d %H:%M:%S}")
        print(f"服务状态 : {'在线' if up else '未启动'} ({config.get('host')}:{config.get('port')})")
        print(f"同步器   : {UPDATER}")
        print(f"服务程序 : {SERVER}")
        if not up:
            print("\n提示：数据同步用 数据更新.exe（可反复运行直到完全同步）；查询前先运行 stockdb.exe。")
        return 0

    if not config.get("enabled", True):
        print("data.free_stockdb.enabled=false，跳过")
        return 0
    if not up:
        print(f"服务未启动（{config.get('host')}:{config.get('port')}）。请先运行 {SERVER}")
        return 2

    rows = coverage(config)
    for r in rows:
        print(f"  [{r['verdict']:5s}] {r['code']:8s} {r['frequency']:4s} "
              f"{str(r['rows']):>8s} rows  {r['first']} -> {r['last']}")

    if args.snapshot:
        out_dir = BASE / config.get("snapshot_dir", DEFAULT_CONFIG["snapshot_dir"])
        out_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d")
        (out_dir / f"coverage-{stamp}.json").write_text(json.dumps(
            {"generated_at": datetime.now().isoformat(timespec="seconds"), "store": stats,
             "config": {k: config[k] for k in ("host", "port", "history_start")}, "coverage": rows},
            ensure_ascii=False, indent=2), encoding="utf-8")
        (out_dir / f"coverage-{stamp}.md").write_text(summarize(rows, stats, config), encoding="utf-8")
        print(f"落盘：{out_dir / f'coverage-{stamp}.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
