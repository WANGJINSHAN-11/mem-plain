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

import json
import re
from dataclasses import dataclass, field
from datetime import date

from .store import MemoryStore, day_of, parse_day

DEFAULT_NOTE_SNIPPET = 300


@dataclass
class EventHit:
    ts: str
    text: str
    tags: list[str] = field(default_factory=list)


@dataclass
class LineHit:
    name: str
    line: int
    text: str


@dataclass
class SectionHit:
    title: str
    snippet: str


@dataclass
class SearchResult:
    query: str = ""
    events: list[EventHit] = field(default_factory=list)
    archived_events: list[EventHit] = field(default_factory=list)
    archive_lines: list[LineHit] = field(default_factory=list)
    detail_sections: list[SectionHit] = field(default_factory=list)
    note_lines: list[LineHit] = field(default_factory=list)


# ── 匹配 ──────────────────────────────────────────────────

def _match_events(store: MemoryStore, path, *, q: str, want_tags: list[str],
                  d_after: date | None, d_before: date | None, limit: int) -> list[EventHit]:
    """按 query / tag / 日期过滤一份 JSONL；坏行退化成原文子串匹配。"""
    hits: list[EventHit] = []
    if not path.exists():
        return hits
    for line in store.read_lines(path):
        try:
            e = json.loads(line)
        except json.JSONDecodeError:
            if q and q in line.lower():
                hits.append(EventHit("", line, []))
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
        hits.append(EventHit(str(e.get("ts", "")), body, etags))
    return hits[-limit:]


def search(store: MemoryStore, query: str = "", limit: int = 20, tag: str = "",
           after: str = "", before: str = "", include_archive: bool = True,
           include_notes: bool = True) -> SearchResult:
    q = (query or "").strip().lower()
    want_tags = [t.strip().lower() for t in (tag or "").split(",") if t.strip()]
    d_after, d_before = parse_day(after), parse_day(before)

    res = SearchResult(query=query or "")
    res.events = _match_events(store, store.journal(), q=q, want_tags=want_tags,
                               d_after=d_after, d_before=d_before, limit=limit)

    if include_archive:
        res.archived_events = _match_events(store, store.journal_archive(), q=q, want_tags=want_tags,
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
                    res.archive_lines.append(LineHit(f.name, i, s))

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
                    res.note_lines.append(LineHit(rel, i, s))

    # FACT 资料层（FACT.detail.md）：按节匹配，给出节名 + 首条命中行
    if q and store.detail().exists():
        try:
            dtxt = store.read_text(store.detail())
        except OSError:
            dtxt = ""
        for block in re.split(r"(?m)^## ", dtxt)[1:]:
            title, _, body = block.partition("\n")
            if q not in block.lower():
                continue
            snippet = next((ln.strip() for ln in body.splitlines() if q in ln.lower()), "")
            if len(snippet) > 240:
                snippet = snippet[:240] + "…"
            res.detail_sections.append(SectionHit(title.strip(), snippet))

    return res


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
            out.append(f"[{h.ts}] {h.text}{tail}")
    else:
        q = (res.query or "").strip()
        out.append(f"JOURNAL 里没找到{'含 ' + repr(q) if q else '匹配记录'}（可能只在归档里，见下）")

    if res.archived_events:
        out.append(f"归档事件命中 {len(res.archived_events)} 条（JOURNAL.archive.jsonl，不进每次注入，按需 memory_read 读原文）：")
        for h in res.archived_events:
            tail = f"　（tags: {', '.join(h.tags)}）" if h.tags else ""
            out.append(f"[{h.ts}]（归档） {h.text}{tail}")

    if res.archive_lines:
        out.append("归档文件命中 %d 行（不进每次注入，按需 memory_read 读原文）：" % len(res.archive_lines))
        for h in res.archive_lines[:limit]:
            out.append(f"[{h.name}:{h.line}] {h.text}")

    if res.detail_sections:
        out.append('FACT 资料层命中 %d 节（FACT.detail.md，不进注入；memory_read("FACT.detail.md") 读全文）：' % len(res.detail_sections))
        for h in res.detail_sections[:limit]:
            out.append(f"[资料层·{h.title}] {h.snippet}")

    if res.note_lines:
        out.append("notes 命中 %d 行（notes/*.md，不进每次注入；memory_read(filename=\"notes/文件名.md\") 读全文）：" % len(res.note_lines))
        for h in res.note_lines[:limit]:
            out.append(f"[{h.name}:{h.line}] {h.text}")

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
