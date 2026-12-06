# -*- coding: utf-8 -*-
"""data/raw_archive.py —— 原始上游响应归档 + 离线重放 ★2026-10-03 新增

要解决的实测问题
----------------
审计实测：**上游 JSON/HTML 基本不落盘**。
  · `incremental_daily_astock.py --no-raw` 名字有误导性 —— 它控制的是**要不要再写一份
    不复权的价格副本**（`:277-289`），不是原始响应归档；
  · `backfill_finance_ts_em.py:369` 等写的是**解析后的摘要统计**，不是响应体；
  · 分钟/逐笔用 `to_parquet` 直接写解析结果。
⇒ 后果：「是上游变了，还是我们解析错了」这个问题**无法回答**。本次审计里
  `margin_stock` 四列语义错位、`preclose`/除权日缺陷、`ann_date` 年报错位，
  全都只能靠事后考古推断。

本模块做什么（照抄 CNEquity `storage/raw_archive.py` 的取舍）
------------------------------------------------------------
内容寻址归档 + 脱敏元信息 sidecar + 离线重放：
    <root>/<dataset>/source=<src>/captured_date=<UTC日>/<sha256>.gz
    <root>/.../<sha256>.json          ← sidecar：URL（已脱敏）/状态码/字节数/时间
要点：
  · gzip 用 `mtime=0` ⇒ **同内容得同字节**，可复现；
  · 原子创建、**不覆盖**已存在的内容（同哈希即同字节，重写无意义）；
  · 命中时**重新解压 + 重新哈希**校验，不因为「路径和长度看起来对」就信任；
  · **脱敏是硬约束**：token / authorization / cookie / api_key / sign / password /
    proxy 一律从 URL 与元信息里剔除，只留值长度；
  · `replay()` 用**当前**解析器重跑归档字节 ⇒ 直接回答「上游变了 vs 解析错了」。

为什么默认 dry-run
------------------
归档会持续吃磁盘。默认只**记录将要归档什么**（写 `_dryrun.log`），
要真正落盘必须显式 `DSQ_RAW_ARCHIVE=1`。这样它不会变成一个无人察觉的爆盘源。

用法
----
    from data.raw_archive import capture, archive_bytes, replay, stats

    # 在 fetcher 的边界处
    with capture("eastmoney", dataset="fund_flow") as ch:
        r = session.get(url, params=params, timeout=...)   # 照旧
        ch.publish(url, params=params, status=r.status_code,
                   body=r.content, content_type=r.headers.get("content-type"))
        return parse(r)

    # 事后重放
    replay(record, my_parser)      # 用今天的解析器重跑当年的字节

CLI：
    python data/raw_archive.py stats
    python data/raw_archive.py verify                 # 重新哈希校验全部归档
    python data/raw_archive.py replay <sha256> --dry  # 找出这条归档并试图解析
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import re
import sys
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
DEFAULT_ROOT = BASE / "data" / "raw_archive"

ENABLE_ENV = "DSQ_RAW_ARCHIVE"          # 1/on 才真正落盘
ROOT_ENV = "DSQ_RAW_ARCHIVE_ROOT"
MAX_BYTES = 40 * 1024 * 1024            # 单条上限 40MB（防呆）
COMPRESS_LEVEL = 6

# 敏感键：**不能**进归档。归档是审计工件，不是凭据仓库。
_SENSITIVE_KEY = re.compile(
    r"(token|secret|passwd|password|authorization|auth|cookie|session|"
    r"api[_-]?key|access[_-]?key|sign|signature|credential|private)",
    re.I)

# 内容形态标注（判断「到底拿到了什么」比状态码更重要 —— HTTP 200 也可能是风控页）
_CHALLENGE_MARKERS = (b"captcha", b"challenge", b"access denied", b"verify",
                      b"\xe9\xaa\x8c\xe8\xaf\x81\xe7\xa0\x81")   # 验证码
_HTML_PREFIX = (b"<!doctype html", b"<html")


class CaptureDisabled:
    pass


_CH = threading.local()


def _enabled() -> bool:
    v = os.environ.get(ENABLE_ENV, "0").strip().lower()
    return v in ("1", "on", "true", "yes")


def archive_root() -> Path:
    return Path(os.environ.get(ROOT_ENV) or DEFAULT_ROOT)


# --------------------------------------------------------------- 脱敏
def sanitize_url(url: str, params: dict | None = None) -> str:
    """去掉 URL 与 query 里的敏感值，只留「有个参数」这个事实 + 值长度。

    ★只丢值、不丢键：审计需要知道「当时带了 api_key」，但不需要知道它是什么。
    """
    s = str(url)
    # ① URL 自带的 query
    if "?" in s:
        head, _, q = s.partition("?")
        q = re.sub(r"([^&=]+)=([^&]*)",
                   lambda m: f"{m.group(1)}=<len:{len(m.group(2))}>", q)
        s = head + "?" + q
    # ② 其它 URL 形态里的敏感段
    s = re.sub(r"//[^/@\s]+@", "//<redacted>@", s)
    # ③ 调用方单独传的 params
    if params:
        safe = {}
        for k, v in params.items():
            if _SENSITIVE_KEY.search(str(k)):
                safe[k] = f"<len:{len(str(v))}>"
            else:
                safe[k] = v
        s += "  params=" + json.dumps(safe, ensure_ascii=False, sort_keys=True)[:2000]
    return s


def sanitize_metadata(meta: dict) -> dict:
    out = {}
    for k, v in (meta or {}).items():
        if _SENSITIVE_KEY.search(str(k)):
            out[k] = f"<len:{len(str(v))}>"
        elif isinstance(v, dict):
            out[k] = sanitize_metadata(v)
        else:
            out[k] = v if not isinstance(v, (bytes, bytearray)) else f"<bytes:{len(v)}>"
    return out


def classify_body(body: bytes, content_type: str = "") -> str:
    """判断响应体的**形态**。HTTP 200 也可能是风控/挑战页 —— 单看状态码会漏。"""
    if not body:
        return "empty"
    head = body[:4096].lstrip().lower()
    if any(m in head for m in _CHALLENGE_MARKERS):
        return "challenge_page"
    if any(head.startswith(p) for p in _HTML_PREFIX):
        return "html"
    if head[:1] in (b"{", b"["):
        return "json"
    if body[:2] == b"PK":
        return "zip_xlsx"
    if body[:4] == b"%PDF":
        return "pdf"
    ct = (content_type or "").lower()
    if "json" in ct:
        return "json_by_content_type"
    return "binary"


# --------------------------------------------------------------- 归档
def _blob_paths(root: Path, dataset: str, source: str, captured: str, sha: str) -> tuple[Path, Path]:
    d = root / dataset / f"source={source}" / f"captured_date={captured}"
    return d / f"{sha}.gz", d / f"{sha}.json"


def _sha256(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def archive_bytes(body: bytes, *, dataset: str, source: str, url: str = "",
                  params: dict | None = None, status: int | None = None,
                  content_type: str = "", meta: dict | None = None,
                  root: Path | None = None, dry: bool | None = None) -> dict:
    """归档一份响应体。返回归档记录（无论是否真的落盘）。"""
    if not isinstance(body, (bytes, bytearray)):
        raise TypeError("archive_bytes 需要 bytes")
    body = bytes(body)
    sha = _sha256(body)
    captured = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    root = Path(root) if root else archive_root()
    if dry is None:
        dry = not _enabled()

    rec = {
        "sha256": sha,
        "dataset": dataset,
        "source": source,
        "captured_date": captured,
        "captured_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "payload_bytes": len(body),
        "body_form": classify_body(body, content_type),
        "http_status": status,
        "content_type": content_type,
        "url": sanitize_url(url, params),
        "meta": sanitize_metadata(meta or {}),
        "archived": False,
        "dry_run": bool(dry),
    }
    if len(body) > MAX_BYTES:
        rec["skipped"] = f"payload_too_large:{len(body)}"
        _note(rec, root)
        return rec
    if dry:
        _note(rec, root)
        return rec

    gz_path, side_path = _blob_paths(root, dataset, source, captured, sha)
    gz_path.parent.mkdir(parents=True, exist_ok=True)

    # 已存在 → **重新解压 + 重新哈希**校验，不信任「路径看起来对」
    if gz_path.exists():
        try:
            if _sha256(gzip.decompress(gz_path.read_bytes())) == sha:
                rec["archived"] = True
                rec["reused"] = True
                return rec
            rec["skipped"] = "path_exists_but_content_differs"
            _note(rec, root)
            return rec
        except Exception as e:
            rec["skipped"] = f"existing_blob_unreadable:{type(e).__name__}"
            _note(rec, root)
            return rec

    # gzip mtime=0 ⇒ 同内容得同字节，可复现
    buf = gzip.compress(body, compresslevel=COMPRESS_LEVEL, mtime=0)
    tmp = gz_path.with_name(f".{gz_path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_bytes(buf)
        os.replace(tmp, gz_path)          # 原子：要么没有，要么完整
    except Exception as e:
        rec["skipped"] = f"write_failed:{type(e).__name__}"
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass
        _note(rec, root)
        return rec

    rec["compressed_bytes"] = len(buf)
    rec["payload_path"] = str(gz_path.relative_to(root))
    rec["metadata_path"] = str(side_path.relative_to(root))
    try:
        s = side_path.with_name(f".{side_path.name}.{os.getpid()}.tmp")
        s.write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(s, side_path)
    except Exception:
        pass
    rec["archived"] = True
    return rec


def _note(rec: dict, root: Path) -> None:
    """dry-run / 跳过也留一行痕，否则「没归档」会被误读成「没发生」。"""
    try:
        root.mkdir(parents=True, exist_ok=True)
        with open(root / "_dryrun.log", "a", encoding="utf-8") as f:
            f.write(json.dumps({k: rec.get(k) for k in
                                ("captured_at", "dataset", "source", "sha256",
                                 "payload_bytes", "body_form", "http_status",
                                 "dry_run", "skipped", "url")},
                               ensure_ascii=False) + "\n")
    except Exception:
        pass


# ------------------------------------------------------- 采集侧 capture 通道
class Channel:
    """fetcher 在**边界处**调用 publish()；不 publish 就没有归档，无副作用。"""

    def __init__(self, source: str, dataset: str):
        self.source, self.dataset = source, dataset
        self.published = 0

    def publish(self, body: bytes, url: str = "", params: dict | None = None,
                status: int | None = None, content_type: str = "",
                meta: dict | None = None) -> dict:
        rec = archive_bytes(body, dataset=self.dataset, source=self.source, url=url,
                            params=params, status=status, content_type=content_type, meta=meta)
        self.published += 1
        return rec


@contextmanager
def capture(source: str, dataset: str):
    """把当前线程的 capture 通道打开。嵌套时内层覆盖外层，退出后恢复。

    刻意**不**在没打开通道时自动归档：那样会让每个 fetcher 都被动吃磁盘，
    而「要不要留原始载荷」是部署决策（也涉及源的许可），不该由库替用户决定。
    """
    prev = getattr(_CH, "channel", None)
    ch = Channel(source, dataset)
    _CH.channel = ch
    try:
        yield ch
    finally:
        _CH.channel = prev


def current_channel() -> Channel | None:
    return getattr(_CH, "channel", None)


def publish_here(body: bytes, **kw) -> dict | None:
    """便捷入口：若当前线程有打开的通道就归档，否则返回 None（不报错）。"""
    ch = current_channel()
    if ch is None:
        return None
    return ch.publish(body, **kw)


# --------------------------------------------------------------- 重放
def replay(record: dict, parser, root: Path | None = None):
    """用**当前**解析器重跑一条归档记录。

    ★这才是归档的意义所在：同一个字节，喂给今天的解析器。
      · 今天能解析、当年不能 ⇒ 当年是解析器的错
      · 今天也不能 ⇒ 上游变了（或这份载荷本身就不是预期形态）
    """
    root = Path(root) if root else archive_root()
    rel = record.get("payload_path")
    if not rel:
        sha = record.get("sha256")
        cands = list(root.rglob(f"{sha}.gz")) if sha else []
        if not cands:
            raise FileNotFoundError(f"找不到归档载荷：{rel or record.get('sha256')}")
        p = cands[0]
    else:
        p = root / rel
    if not p.exists():
        raise FileNotFoundError(str(p))
    raw = gzip.decompress(p.read_bytes())
    got = _sha256(raw)
    if record.get("sha256") and got != record["sha256"]:
        raise ValueError(f"归档内容哈希不符：记录 {record['sha256'][:16]}… 实测 {got[:16]}…")
    return parser(raw, record)


def iter_records(root: Path | None = None):
    root = Path(root) if root else archive_root()
    if not root.exists():
        return
    for side in root.rglob("*.json"):
        if side.name.startswith("_"):
            continue
        try:
            yield json.loads(side.read_text(encoding="utf-8")), side
        except Exception:
            continue


def verify(root: Path | None = None) -> int:
    """逐条重新解压 + 重新哈希。任何不符都是坏归档，必须报出来。"""
    root = Path(root) if root else archive_root()
    n = bad = 0
    for rec, side in iter_records(root):
        n += 1
        rel = rec.get("payload_path")
        if not rel:
            print(f"  !! sidecar 缺 payload_path: {side}")
            bad += 1
            continue
        p = root / rel
        try:
            raw = gzip.decompress(p.read_bytes())
            if _sha256(raw) != rec["sha256"]:
                print(f"  !! 哈希不符 {rel}")
                bad += 1
        except Exception as e:
            print(f"  !! 无法读取 {rel}: {type(e).__name__}")
            bad += 1
    print(f"校验完成：{n} 条，异常 {bad} 条")
    return 1 if bad else 0


def stats(root: Path | None = None) -> int:
    root = Path(root) if root else archive_root()
    print(f"归档根目录 : {root}")
    print(f"启用       : {_enabled()}（环境变量 {ENABLE_ENV}=1 才真正落盘；默认 dry-run）")
    if not root.exists():
        print("  目录不存在 —— 尚未归档过任何东西")
        return 0
    n = 0
    tot = comp = 0
    by_form: dict[str, int] = {}
    by_src: dict[str, int] = {}
    for rec, _ in iter_records(root):
        n += 1
        tot += int(rec.get("payload_bytes") or 0)
        comp += int(rec.get("compressed_bytes") or 0)
        by_form[rec.get("body_form", "?")] = by_form.get(rec.get("body_form", "?"), 0) + 1
        by_src[rec.get("source", "?")] = by_src.get(rec.get("source", "?"), 0) + 1
    print(f"  已归档 {n} 条，原始 {tot/1048576:.2f} MB → 压缩 {comp/1048576:.2f} MB")
    print(f"  形态分布: {by_form}")
    print(f"  来源分布: {by_src}")
    dry = root / "_dryrun.log"
    if dry.exists():
        lines = dry.read_text(encoding="utf-8").strip().splitlines()
        print(f"  dry-run 记录 {len(lines)} 条（{dry}）")
        for ln in lines[-5:]:
            try:
                r = json.loads(ln)
                print(f"    {r.get('captured_at')} {r.get('source')}/{r.get('dataset')} "
                      f"{r.get('body_form')} {r.get('payload_bytes')}B status={r.get('http_status')}")
            except Exception:
                pass
    return 0


def _diagnose_payload(raw: bytes) -> dict:
    """不依赖具体解析器，先给出「这份载荷是什么形态」的诊断。"""
    d = {"bytes": len(raw), "form": classify_body(raw)}
    head = raw[:400]
    try:
        d["head_utf8"] = head.decode("utf-8", errors="replace")
    except Exception:
        d["head_hex"] = head[:120].hex()
    return d


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="原始响应归档与重放")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("stats", help="看归档现状")
    s.add_argument("--root", default=None)
    s.set_defaults(fn=lambda a: stats(Path(a.root) if a.root else None))
    v = sub.add_parser("verify", help="重新哈希校验全部归档")
    v.add_argument("--root", default=None)
    v.set_defaults(fn=lambda a: verify(Path(a.root) if a.root else None))
    r = sub.add_parser("replay", help="按 sha256 找出归档并诊断")
    r.add_argument("sha")
    r.add_argument("--root", default=None)
    r.set_defaults(fn=lambda a: _cmd_replay(a))
    t = sub.add_parser("selftest", help="自检：归档→校验→重放→脱敏")
    t.add_argument("--root", default=None)
    t.set_defaults(fn=lambda a: _cmd_selftest(a))
    args = ap.parse_args(argv)
    return args.fn(args)


def _cmd_replay(a) -> int:
    root = Path(a.root) if a.root else archive_root()
    for rec, _ in iter_records(root):
        if rec.get("sha256", "").startswith(a.sha):
            diag = replay(rec, lambda raw, r: _diagnose_payload(raw), root)
            print(json.dumps({k: rec.get(k) for k in
                              ("sha256", "dataset", "source", "captured_at",
                               "http_status", "url")}, ensure_ascii=False, indent=1))
            print("重放诊断:", json.dumps(diag, ensure_ascii=False, indent=1))
            return 0
    print(f"找不到 sha 以 {a.sha} 开头的归档")
    return 1


def _cmd_selftest(a) -> int:
    """自检：不依赖网络，验证归档/校验/重放/脱敏四条链路。"""
    import tempfile
    root = Path(a.root) if a.root else Path(tempfile.mkdtemp(prefix="rawarch-"))
    os.environ[ENABLE_ENV] = "1"
    ok = True
    body = b'{"result":{"data":[{"code":"600519","close":1700.0}]}}'
    rec = archive_bytes(body, dataset="selftest", source="unit",
                        url="https://example.com/api?api_key=SECRET123&page=1",
                        params={"token": "abcdef", "page": 2},
                        status=200, content_type="application/json",
                        meta={"authorization": "Bearer xyz"}, root=root)
    print("1) 归档:", {k: rec.get(k) for k in
                      ("archived", "sha256", "payload_bytes", "compressed_bytes", "body_form")})
    ok &= bool(rec.get("archived")) and rec["body_form"] == "json"
    # 脱敏
    print("2) 脱敏 URL:", rec["url"])
    ok &= "SECRET123" not in rec["url"] and "abcdef" not in rec["url"]
    ok &= rec["meta"]["authorization"].startswith("<len:")
    # 不覆盖重复内容
    rec2 = archive_bytes(body, dataset="selftest", source="unit", root=root)
    print("3) 重复内容 reused:", rec2.get("reused"))
    ok &= bool(rec2.get("reused"))
    # 校验
    rc = verify(root)
    print("4) verify rc:", rc)
    ok &= rc == 0
    # 重放
    diag = replay(rec, lambda raw, r: _diagnose_payload(raw), root)
    print("5) 重放诊断:", {k: diag[k] for k in ("bytes", "form")})
    ok &= diag["bytes"] == len(body)
    # 挑战页识别（HTTP 200 也可能是风控页）
    print("6) 挑战页识别:", classify_body(b"<html>captcha challenge</html>"),
          "| 空响应:", classify_body(b""), "| xlsx:", classify_body(b"PK\x03\x04xxx"))
    ok &= classify_body(b"<html>captcha</html>") == "challenge_page"
    # 超大载荷拒绝
    big = archive_bytes(b"x" * (MAX_BYTES + 1), dataset="selftest", source="unit", root=root)
    print("7) 超大载荷:", big.get("skipped"))
    ok &= str(big.get("skipped", "")).startswith("payload_too_large")
    # 哈希不符必须报错
    try:
        replay({**rec, "sha256": "0" * 64}, lambda raw, r: raw, root)
        print("8) 哈希篡改检测: ✗ 没报错")
        ok = False
    except ValueError:
        print("8) 哈希篡改检测: ✓ 已拒绝")
    print("\nSELFTEST:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
