#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""memplain.index —— 检索与摘要层。

memory_search 的匹配逻辑以前在 server.py 里写了两遍（JOURNAL 一遍、归档事件一遍），
这一层把它合到一套：主 JOURNAL、归档事件、*.archive.md、FACT.detail.md、notes/*.md
都走同一组 query / tag / 日期规则。

另外提供 memory_digest 的渲染：一次拿全「FACT 目录 + 最近几条 JOURNAL + notes 列表」，
给新会话开场、或者上下文被压缩之后回顾用。
"""

from __future__ import annotations

import hashlib
import json
import re
import urllib.parse
from dataclasses import dataclass, field
from datetime import date

from .store import MemoryStore, day_of, parse_day

DEFAULT_NOTE_SNIPPET = 300
ID_VERSION = "v1"

# 来源类型 → ID 里的短码
_ID_CODES = {
    "journal": "j",
    "journal_archive": "ja",
    "fact": "f",
    "detail": "d",
    "archive": "a",
    "note": "n",
}


def _fingerprint(text: str) -> str:
    """条目内容指纹（sha256 前 16 位）。换行统一成 \\n，其余原样。"""
    norm_text = str(text).replace("\r\n", "\n").replace("\r", "\n")
    return hashlib.sha256(norm_text.encode("utf-8", errors="replace")).hexdigest()[:16]


def make_entry_id(kind: str, path: str, line: int, content: str) -> str:
    """稳定、可校验的条目 ID：v1:<码>:<相对路径>:L<起始行>:<内容指纹>。

    kind 见 _ID_CODES；path 是记忆目录下的相对路径（统一用 /）；line 从 1 起。
    内容变了 / 行号变了，ID 就变——旧 ID 随即失效，避免错认到同行的新内容。
    """
    code = _ID_CODES[kind]
    quoted = urllib.parse.quote(str(path).replace("\\", "/"), safe="/._-")
    return f"{ID_VERSION}:{code}:{quoted}:L{int(line)}:{_fingerprint(content)}"


def _event_canonical(entry: dict | None, raw_line: str) -> str:
    """JOURNAL 事件参与指纹计算的规范文本（ts + 排序后的 tags + text）。"""
    if not isinstance(entry, dict):
        return raw_line
    tags = sorted(str(t) for t in (entry.get("tags") or []))
    return json.dumps(
        {"ts": str(entry.get("ts", "")), "tags": tags, "text": str(entry.get("text", ""))},
        ensure_ascii=False, sort_keys=True,
    )


def _journal_event_id(kind: str, path_name: str, line_no: int,
                      raw_line: str, entry: dict | None) -> str:
    return make_entry_id(kind, path_name, line_no, _event_canonical(entry, raw_line))


@dataclass
class EventHit:
    ts: str
    text: str
    tags: list[str] = field(default_factory=list)
    line: int = 0
    id: str = ""


@dataclass
class LineHit:
    name: str
    line: int
    text: str
    id: str = ""


@dataclass
class SectionHit:
    title: str
    snippet: str
    line: int = 0
    id: str = ""


@dataclass
class SearchResult:
    query: str = ""
    events: list[EventHit] = field(default_factory=list)
    archived_events: list[EventHit] = field(default_factory=list)
    archive_lines: list[LineHit] = field(default_factory=list)
    detail_sections: list[SectionHit] = field(default_factory=list)
    note_lines: list[LineHit] = field(default_factory=list)


# ── 匹配 ──────────────────────────────────────────────────

def _match_events(store: MemoryStore, path, *, kind: str, q: str, want_tags: list[str],
                  d_after: date | None, d_before: date | None, limit: int) -> list[EventHit]:
    """按 query / tag / 日期过滤一份 JSONL；坏行退化成原文子串匹配。"""
    hits: list[EventHit] = []
    if not path.exists():
        return hits
    for lineno, line in enumerate(store.read_lines(path), 1):
        try:
            e = json.loads(line)
        except json.JSONDecodeError:
            if q and q in line.lower():
                hits.append(EventHit("", line, [],
                                     line=lineno,
                                     id=_journal_event_id(kind, path.name, lineno, line, None)))
            continue
        body = str(e.get("text", ""))
        etags = [str(t) for t in (e.get("tags") or [])]
        if q and q not in body.lower() and q not in line.lower():
            continue
        if want_tags and not any(t in {x.lower() for x in etags} for t in want_tags):
            continue
        if d_after or d_before:
            d = day_of(e.get("ts", ""))
            if d is None or (d_after and d < d_after) or (d_before and d > d_before):
                continue
        hits.append(EventHit(str(e.get("ts", "")), body, etags,
                             line=lineno,
                             id=_journal_event_id(kind, path.name, lineno, line, e)))
    return hits[-limit:]


def _detail_sections(dtxt: str):
    """把 FACT.detail.md 按 `## ` 切节，产出 (起始行号, 标题, 节正文, 节纯文本)。

    节纯文本 = 标题行 + 换行 + 节内容（不含 `## ` 前缀），与原 search 的匹配口径一致。
    """
    lines = dtxt.splitlines()
    i, n = 0, len(lines)
    while i < n:
        if lines[i].startswith("## "):
            j = i + 1
            while j < n and not lines[j].startswith("## "):
                j += 1
            block = lines[i:j]
            title = block[0][3:].strip()
            body_lines = block[1:]
            body_text = "\n".join(body_lines)
            yield i + 1, title, body_lines, (title + "\n" + body_text)
            i = j
        else:
            i += 1


def search(store: MemoryStore, query: str = "", limit: int = 20, tag: str = "",
           after: str = "", before: str = "", include_archive: bool = True,
           include_notes: bool = True) -> SearchResult:
    q = (query or "").strip().lower()
    want_tags = [t.strip().lower() for t in (tag or "").split(",") if t.strip()]
    d_after, d_before = parse_day(after), parse_day(before)

    res = SearchResult(query=query or "")
    res.events = _match_events(store, store.journal(), kind="journal", q=q, want_tags=want_tags,
                               d_after=d_after, d_before=d_before, limit=limit)

    if include_archive:
        res.archived_events = _match_events(store, store.journal_archive(), kind="journal_archive",
                                            q=q, want_tags=want_tags,
                                            d_after=d_after, d_before=d_before, limit=limit)

    # 归档文件（*.archive.md）：按行子串匹配
    if q and include_archive:
        for f in store.archive_files():
            try:
                lines = store.read_lines(f)
            except OSError:
                continue
            for i, line in enumerate(lines, 1):
                if q in line.lower():
                    s = line.strip()
                    if len(s) > DEFAULT_NOTE_SNIPPET:
                        s = s[:DEFAULT_NOTE_SNIPPET] + "…"
                    res.archive_lines.append(
                        LineHit(f.name, i, s, id=make_entry_id("archive", f.name, i, line)))

    # notes/*.md（手写笔记）：按行子串匹配
    if q and include_notes:
        for f in store.note_files():
            try:
                lines = store.read_lines(f)
            except OSError:
                continue
            rel = f"notes/{f.name}"
            for i, line in enumerate(lines, 1):
                if q in line.lower():
                    s = line.strip()
                    if len(s) > DEFAULT_NOTE_SNIPPET:
                        s = s[:DEFAULT_NOTE_SNIPPET] + "…"
                    res.note_lines.append(
                        LineHit(rel, i, s, id=make_entry_id("note", rel, i, line)))

    # FACT 资料层（FACT.detail.md）：按节匹配，给出节名 + 首条命中行
    if q and store.detail().exists():
        try:
            dtxt = store.read_text(store.detail())
        except OSError:
            dtxt = ""
        for start_line, title, body_lines, sec_text in _detail_sections(dtxt):
            if q not in sec_text.lower():
                continue
            snippet = next((ln.strip() for ln in body_lines if q in ln.lower()), "")
            if len(snippet) > 240:
                snippet = snippet[:240] + "…"
            res.detail_sections.append(
                SectionHit(title, snippet, line=start_line,
                           id=make_entry_id("detail", "FACT.detail.md", start_line, sec_text)))

    return res


# ── 取用反馈：校验 ID 当前是否仍对应某个有效条目 ──────────────────

def _collect_valid_ids(store: MemoryStore) -> set[str]:
    """枚举当前所有可被 memory_search 命中的条目，算出它们此刻的有效 ID。"""
    ids: set[str] = set()

    for path, kind in ((store.journal(), "journal"), (store.journal_archive(), "journal_archive")):
        if not path.exists():
            continue
        try:
            lines = store.read_lines(path)
        except OSError:
            continue
        for lineno, line in enumerate(lines, 1):
            if not line.strip():
                continue
            try:
                e = json.loads(line)
            except json.JSONDecodeError:
                e = None
            ids.add(_journal_event_id(kind, path.name, lineno, line, e))

    for f in store.archive_files():
        try:
            lines = store.read_lines(f)
        except OSError:
            continue
        for lineno, line in enumerate(lines, 1):
            if line.strip():
                ids.add(make_entry_id("archive", f.name, lineno, line))

    for f in store.note_files():
        rel = f"notes/{f.name}"
        try:
            lines = store.read_lines(f)
        except OSError:
            continue
        for lineno, line in enumerate(lines, 1):
            if line.strip():
                ids.add(make_entry_id("note", rel, lineno, line))

    if store.detail().exists():
        try:
            dtxt = store.read_text(store.detail())
        except OSError:
            dtxt = ""
        for start_line, _title, _body_lines, sec_text in _detail_sections(dtxt):
            ids.add(make_entry_id("detail", "FACT.detail.md", start_line, sec_text))

    return ids


def validate_entry_ids(store: MemoryStore, ids: list[str]) -> list[str]:
    """返回 ids 里当前无效 / 已失效的那些（顺序保留）。"""
    valid = _collect_valid_ids(store)
    return [x for x in ids if x not in valid]


def _empty_reason(res: SearchResult, tag: str, after: str, before: str) -> str:
    bits = []
    q = (res.query or "").strip()
    if q:
        bits.append(f"含 {q!r}")
    want_tags = [t.strip() for t in (tag or "").split(",") if t.strip()]
    if want_tags:
        bits.append("tags=" + ",".join(want_tags))
    d_after, d_before = parse_day(after), parse_day(before)
    if d_after:
        bits.append(f">={d_after}")
    if d_before:
        bits.append(f"<={d_before}")
    return "没找到" + ("（" + " ".join(bits) + "）" if bits else "任何记录")


def render_search(res: SearchResult, limit: int = 20, tag: str = "",
                  after: str = "", before: str = "") -> str:
    if not (res.events or res.archived_events or res.archive_lines
            or res.detail_sections or res.note_lines):
        return _empty_reason(res, tag, after, before)

    out: list[str] = []
    if res.events:
        out.append(f"找到 {len(res.events)} 条 JOURNAL 事件（最近 {len(res.events)} 条）：")
        for h in res.events:
            tail = f"　（tags: {', '.join(h.tags)}）" if h.tags else ""
            out.append(f"[{h.ts}] {h.text}{tail}  [id: {h.id}]")
    else:
        q = (res.query or "").strip()
        out.append(f"JOURNAL 里没找到{'含 ' + repr(q) if q else '匹配记录'}（可能只在归档里，见下）")

    if res.archived_events:
        out.append(f"归档事件命中 {len(res.archived_events)} 条（JOURNAL.archive.jsonl，不进每次注入，按需 memory_read 读原文）：")
        for h in res.archived_events:
            tail = f"　（tags: {', '.join(h.tags)}）" if h.tags else ""
            out.append(f"[{h.ts}]（归档） {h.text}{tail}  [id: {h.id}]")

    if res.archive_lines:
        out.append("归档文件命中 %d 行（不进每次注入，按需 memory_read 读原文）：" % len(res.archive_lines))
        for h in res.archive_lines[:limit]:
            out.append(f"[{h.name}:{h.line}] {h.text}  [id: {h.id}]")

    if res.detail_sections:
        out.append('FACT 资料层命中 %d 节（FACT.detail.md，不进注入；memory_read("FACT.detail.md") 读全文）：' % len(res.detail_sections))
        for h in res.detail_sections[:limit]:
            out.append(f"[资料层·{h.title}] {h.snippet}  [id: {h.id}]")

    if res.note_lines:
        out.append("notes 命中 %d 行（notes/*.md，不进每次注入；memory_read(filename=\"notes/文件名.md\") 读全文）：" % len(res.note_lines))
        for h in res.note_lines[:limit]:
            out.append(f"[{h.name}:{h.line}] {h.text}  [id: {h.id}]")

    if any(h.id for h in res.events) or any(h.id for h in res.archived_events) \
            or any(h.id for h in res.archive_lines) or any(h.id for h in res.detail_sections) \
            or any(h.id for h in res.note_lines):
        out.append("（取用后可回调 memory_feedback(id=\"…\", verdict=\"used|modified|unused\") 回报；条目内容变了 ID 会失效）")

    return "\n".join(out)


# ── 摘要（开场 / 压缩后回顾）────────────────────────────────

def _clip(s: str, n: int = 120) -> str:
    s = " ".join(str(s).split())
    return s if len(s) <= n else s[: n - 1] + "…"


def _fact_outline(store: MemoryStore) -> list[str]:
    """FACT.md 的 1-2 级标题 + 行号。"""
    p = store.fact()
    if not p.exists():
        return []
    out: list[str] = []
    for i, line in enumerate(store.read_lines(p), 1):
        m = re.match(r"^(#{1,2})\s+(.*\S)\s*$", line)
        if m:
            out.append(f"  L{i} {m.group(2)}")
    return out


def _note_list(store: MemoryStore) -> list[str]:
    out: list[str] = []
    for f in store.note_files():
        try:
            lines = store.read_lines(f)
        except OSError:
            continue
        title = ""
        for ln in lines:
            t = ln.strip().lstrip("#").strip()
            if t:
                title = _clip(t, 80)
                break
        out.append(f"  notes/{f.name}（{len(lines)} 行）{title}")
    return out


def digest(store: MemoryStore, recent: int = 10) -> str:
    """返回一段「一页看完」的记忆摘要：FACT 目录 + 最新几条 JOURNAL + notes 列表。"""
    recent = max(1, int(recent or 10))
    out: list[str] = [f"记忆摘要（{store.root}）"]

    # FACT 目录
    outline = _fact_outline(store)
    if outline or store.fact().exists():
        out.append("")
        if outline:
            out.append(f"【FACT.md 目录】（{len(outline)} 节；读某一节用 memory_read(filename=\"FACT.md\", offset=L, limit=N)）")
            out.extend(outline[:60])
            if len(outline) > 60:
                out.append(f"  … 还有 {len(outline) - 60} 节")
        else:
            out.append("【FACT.md 目录】（未发现 ## 小节标题）")

    # 最近 JOURNAL
    entries: list[dict] = []
    jp = store.journal()
    if jp.exists():
        for line in store.read_lines(jp)[-recent:]:
            try:
                entries.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    if entries:
        out.append("")
        out.append(f"【最近 {len(entries)} 条 JOURNAL】")
        for e in entries:
            ts = str(e.get("ts", ""))[:10]
            tags = e.get("tags") or []
            tagstr = f"（{', '.join(str(t) for t in tags)}）" if tags else ""
            out.append(f"  [{ts}] {tagstr}{_clip(e.get('text', ''), 120)}")

    # notes
    notes = _note_list(store)
    if notes:
        out.append("")
        out.append(f"【notes/】（{len(notes)} 篇；memory_read(filename=\"notes/文件名.md\") 读全文）")
        out.extend(notes)

    out.append("")
    out.append("想看更早的：memory_search(query=\"关键词\") / memory_search(tag=\"标签\")；"
               "看全文：memory_read()。")
    return "\n".join(out)
