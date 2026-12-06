# -*- coding: utf-8 -*-
r"""research/import_docs.py — 研报导入（MD/TXT/CSV/DOCX/PDF → 研报库证据）

═══ 为什么（2026-11-30，P2-1）═══
Vibe 的「我的研报」支持导入 PDF/DOCX/TXT/MD/CSV，检索并围绕资料提问；本仓此前只能手写证据。
本模块做**本地文本导入**（不做 OCR，扫描件明确报 unsupported）：
  · `extract_text(path)`：md/txt/csv 直接读；docx 用 python-docx；pdf 用 pypdf；
  · `import_document(con, path)`：按段落切块（默认 ≤800 字/块），每块写一条 evidence
    （source=文件名、quote=原文、kind=disclosed），并建 note；
  · 返回 {note_id, chunks, chars}；空文本/不支持格式 ⇒ 明确报错，不写空证据。
"""
from __future__ import annotations

from pathlib import Path

CHUNK = 800


def extract_text(path) -> str:
    p = Path(path)
    suf = p.suffix.lower()
    if suf in (".txt", ".md", ".csv"):
        for enc in ("utf-8-sig", "utf-8", "gbk"):
            try:
                return p.read_text(encoding=enc)
            except UnicodeDecodeError:
                continue
        raise ValueError("无法解码文本文件：%s" % p)
    if suf == ".docx":
        try:
            from docx import Document
        except Exception as e:                                   # noqa: BLE001
            raise ValueError("DOCX 解析需要 python-docx：%s" % e)
        return "\n".join(par.text for par in Document(str(p)).paragraphs if par.text.strip())
    if suf == ".pdf":
        try:
            from pypdf import PdfReader
        except Exception as e:                                   # noqa: BLE001
            raise ValueError("PDF 解析需要 pypdf：%s" % e)
        reader = PdfReader(str(p))
        return "\n".join((pg.extract_text() or "") for pg in reader.pages)
    raise ValueError("不支持的文件类型：%s（支持 md/txt/csv/docx/pdf；扫描件需 OCR，未支持）" % suf)


def _chunks(text: str, size: int = CHUNK) -> list:
    parts, buf = [], ""
    for para in text.replace("\r\n", "\n").split("\n"):
        para = para.strip()
        if not para:
            continue
        if len(buf) + len(para) + 1 <= size:
            buf = (buf + "\n" + para).strip()
        else:
            if buf:
                parts.append(buf)
            while len(para) > size:
                parts.append(para[:size])
                para = para[size:]
            buf = para
    if buf:
        parts.append(buf)
    return parts


def import_document(con, path, title: str = None, note_id: str = None,
                    chunk_chars: int = CHUNK) -> dict:
    from research import notes as N
    p = Path(path)
    text = extract_text(p)
    if not text.strip():
        raise ValueError("文件无可用文本（扫描版 PDF 需 OCR，未支持）：%s" % p)
    chunks = _chunks(text, int(chunk_chars))
    if not chunks:
        raise ValueError("文件无可导入段落：%s" % p)
    if note_id is None:
        note_id = N.create_note(con, title or p.stem, confidence="disclosed",
                                body=("导入自 %s（%d 块）" % (p.name, len(chunks))))
    for c in chunks:
        N.add_evidence(con, note_id, source=p.name, quote=c, asof="", kind="disclosed")
    return {"note_id": note_id, "chunks": len(chunks), "chars": len(text), "file": str(p)}
