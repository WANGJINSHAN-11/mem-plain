#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""memplain.index —— 检索、打分与渲染层。

数据从 indexdb（SQLite 派生索引）里来，这一层负责：
- 过滤（tag / 日期）+ 相关度打分（关键词命中 × 新近度 × tag × 取用反馈）
- 命中片段（默认给片段，full=True 才给整条原文）
- 渲染 memory_search / memory_digest 的文本输出
- 取用反馈要校验的「当前有效 ID」集合

ID 生成与 Markdown 切节在 indexdb.py，这里 re-export 保持旧接口不变。
"""

from __future__ import annotations

import json
import math
import os
import re
from dataclasses import dataclass, field
from functools import lru_cache
from datetime import date

from .store import MemoryStore, day_of, parse_day
from . import indexdb
from .feedback import iter_feedback

# 旧接口 re-export（server.py / 测试仍从 index 导入）
from .indexdb import ID_VERSION, _ID_CODES, _fingerprint, make_entry_id, \
    _event_canonical, journal_event_id, detail_sections  # noqa: F401

DEFAULT_NOTE_SNIPPET = 300
SNIPPET_WIDTH = 110
# 候选内重排的语义加分权重（仅对词法候选重排，不新增候选）；可用环境变量覆盖
SEM_RERANK_W = float(os.environ.get("MEMPlAIN_RERANK_W", "0.5"))


@dataclass
class EventHit:
    ts: str
    text: str
    tags: list[str] = field(default_factory=list)
    line: int = 0
    id: str = ""
    score: float = 0.0
    snippet: str = ""


@dataclass
class LineHit:
    name: str
    line: int
    text: str
    id: str = ""
    score: float = 0.0


@dataclass
class SectionHit:
    title: str
    snippet: str
    line: int = 0
    id: str = ""
    score: float = 0.0
    name: str = ""


@dataclass
class SearchResult:
    query: str = ""
    events: list[EventHit] = field(default_factory=list)
    archived_events: list[EventHit] = field(default_factory=list)
    archive_lines: list[LineHit] = field(default_factory=list)
    detail_sections: list[SectionHit] = field(default_factory=list)
    note_lines: list[LineHit] = field(default_factory=list)
    total_events: int = 0
    semantic_used: bool = False


# ── 打分 ──────────────────────────────────────────────────

def _query_terms(q: str) -> list[str]:
    return [t for t in re.split(r"\s+", q.strip().lower()) if t]


def _make_snippet(text: str, terms: list[str], width: int = SNIPPET_WIDTH) -> str:
    """命中关键词前后各取一段；没有命中（空查询）就只截前面。"""
    if not terms:
        return text if len(text) <= width else text[: width - 1] + "…"
    low = text.lower()
    pos = -1
    for t in terms:
        p = low.find(t)
        if p >= 0 and (pos < 0 or p < pos):
            pos = p
    if pos < 0:
        return text if len(text) <= width else text[: width - 1] + "…"
    half = max(20, (width - 12) // 2)
    start = max(0, pos - half)
    end = min(len(text), start + width)
    s = text[start:end]
    if start > 0:
        s = "…" + s
    if end < len(text):
        s = s + "…"
    return s


@lru_cache(maxsize=8192)
def _recency_bonus(day: str | None, today: date) -> float:
    if not day:
        return 0.0
    try:
        d = date.fromisoformat(day[:10])
    except ValueError:
        return 0.0
    days = max(0, (today - d).days)
    # 只做轻度加权：旧事不能因为「旧」就沉底（记忆曲线衰减的终点是一句话，不是消失）
    return 1.2 * math.exp(-days / 180.0)


def _score(q: str, terms: list[str], haystack: str, *, day: str | None,
           tags: list[str], today: date, fb_weight: float = 0.0,
           extra: float = 0.0, haystack_low: str | None = None,
           tag_l: set[str] | list[str] | None = None) -> float | None:
    """返回相关度分数；不匹配返回 None。q 为空时返回 0（纯过滤）。

    haystack_low / tag_l 是预热的全部小写副本（事件缓存里带，省掉每次 lower）。
    """
    if not q:
        return 0.0
    hs = haystack_low if haystack_low is not None else haystack.lower()
    phrase = q  # 调用方一律传 ql（已小写）
    if phrase in hs:
        cnt = hs.count(phrase)
        base = 10.0 + min(5.0, (cnt - 1) * 1.0)
    else:
        hits = sum(1 for t in terms if t in hs)
        if hits == 0:
            return None
        base = 6.0 * hits / len(terms)
    score = base + _recency_bonus(day, today)
    if tag_l is None:
        tag_l = {str(t).lower() for t in tags}
    term_hits = sum(1 for t in terms if any(t in tg for tg in tag_l))
    if term_hits:
        score += min(3.0, 1.5 * term_hits)
    score += fb_weight + extra
    return score


def _feedback_weights(store: MemoryStore) -> dict[str, float]:
    """从 feedback.jsonl 里算出每个条目 ID 的加权：used/modified 加分，unused 轻扣。"""
    out: dict[str, float] = {}
    try:
        for rec in iter_feedback(store.root):
            mid = str(rec.get("id", ""))
            if not mid:
                continue
            out[mid] = min(3.0, out.get(mid, 0.0) + (1.5 if rec["verdict"] != "unused" else -0.065 * 3))
    except Exception:
        pass
    return out


# ── 匹配 ──────────────────────────────────────────────────

def _tag_ok(etags: list[str], want_tags: list[str]) -> bool:
    if not want_tags:
        return True
    low = {str(t).lower() for t in etags}
    return any(t in low for t in want_tags)


def _day_ok(day: str | None, d_after, d_before) -> bool:
    if not d_after and not d_before:
        return True
    if not day:
        return False
    d = date.fromisoformat(day[:10])
    if d_after and d < d_after:
        return False
    if d_before and d > d_before:
        return False
    return True


def _match_events(events: list[dict], *, q: str, terms: list[str], want_tags: list[str],
                  d_after, d_before, limit: int, today: date,
                  fb_weights: dict[str, float],
                  sim_map: dict[str, float] | None = None,
                  rerank=None) -> list[EventHit]:
    hits: list[EventHit] = []
    for e in events:
        if not _day_ok(e["day"], d_after, d_before):
            continue
        if not _tag_ok(e["tags"], want_tags):
            continue
        low = e.get("low")
        haystack = "" if low is not None else e["text"] + " " + " ".join(e["tags"])
        sc = _score(q, terms, haystack, day=e["day"], tags=e["tags"], today=today,
                    fb_weight=fb_weights.get(e["id"], 0.0),
                    haystack_low=low, tag_l=e.get("tagl"))
        if sc is None:
            # 语义兜底：只有调用方传了 sim_map（词法完全没命中）才走这里
            if sim_map and q:
                sim = sim_map.get(e["id"], 0.0)
                if sim < 0.42:
                    continue
                sc = sim * 10.0 + _recency_bonus(e["day"], today) * 0.5 + fb_weights.get(e["id"], 0.0)
            else:
                continue
        hits.append(EventHit(
            ts=e["ts"], text=e["text"], tags=e["tags"], line=e["line"], id=e["id"],
            score=sc, snippet="",
        ))
    # 打分排序：有 query 按相关度（同分旧的在后、新的在前），没有 query 保持时间顺序取最近
    hits.sort(key=lambda h: (h.score, h.ts), reverse=True)
    if q:
        if rerank is not None and hits:
            # 候选内重排：只调整词法已命中的候选的分数，不往里加新条目
            rerank(hits)
            hits.sort(key=lambda h: (h.score, h.ts), reverse=True)
        hits = hits[:limit]
    else:
        # 空查询：按时间倒序取最新 limit 条（JOURNAL 最新在前）
        hits.sort(key=lambda h: h.ts, reverse=True)
        hits = hits[:limit]
    # 片段只给最终入选的几条做（不必给全部候选做）
    for h in hits:
        h.snippet = _make_snippet(h.text, terms)
    return hits


# ── 检索入口 ──────────────────────────────────────────────

def _has_hits(res: SearchResult) -> bool:
    return bool(res.events or res.archived_events or res.archive_lines
                or res.detail_sections or res.note_lines)


def search(store: MemoryStore, query: str = "", limit: int = 20, tag: str = "",
           after: str = "", before: str = "", include_archive: bool = True,
           include_notes: bool = True, full: bool = False,
           semantic: bool = True) -> SearchResult:
    """检索入口。

    词法是主干：先跑一遍纯词法（排序与 0.9.1 完全一致）。
    词法**一条都没命中**时才用语义兜底（cosine >= 0.42 的条目当候选）；
    词法有命中时不掺语义——2026-12-22 的 0.10.1 压测证明混合打分会把
    同模板的高相似噪声抬到真答案前面（first 56→30、ok 136→51）。
    """
    q = (query or "").strip()
    ql = q.lower()
    terms = _query_terms(q)
    want_tags = [t.strip().lower() for t in (tag or "").split(",") if t.strip()]
    d_after, d_before = parse_day(after), parse_day(before)
    today = date.today()
    limit = max(1, int(limit or 20))

    idx = indexdb.get_index(store)
    idx.refresh()
    fb = _feedback_weights(store)

    # 候选内重排用的嵌入器（模型不在就跳过，退回纯词法）
    rerank_emb = None
    if ql and semantic:
        try:
            from . import semantic as _sem
            rerank_emb = _sem.get_embedder()
        except Exception:
            rerank_emb = None

    def sem_rerank(hits: list[EventHit]) -> None:
        """给词法已命中的前若干条候选按语义相似度微调分数（不加新条目）。"""
        if rerank_emb is None or not hits:
            return
        from . import semantic as _sem
        pool = hits[: max(limit * 3, limit + 10)]
        try:
            sims = _sem.embed_similarities(rerank_emb, q, [h.text for h in pool])
        except Exception:
            return
        for h, s in zip(pool, sims):
            h.score += SEM_RERANK_W * s

    def run(sim_map: dict[str, float] | None) -> SearchResult:
        res = SearchResult(query=query or "")
        ev_all = idx.all_events(include_archive=include_archive)
        res.total_events = sum(1 for e in ev_all if e["kind"] == "journal")
        main_ev = [e for e in ev_all if e["kind"] == "journal"]
        arch_ev = [e for e in ev_all if e["kind"] == "journal_archive"]

        rerank = sem_rerank if sim_map is None else None
        main_hits = _match_events(main_ev, q=ql, terms=terms, want_tags=want_tags,
                                  d_after=d_after, d_before=d_before, limit=limit,
                                  today=today, fb_weights=fb, sim_map=sim_map,
                                  rerank=rerank)
        arch_hits = _match_events(arch_ev, q=ql, terms=terms, want_tags=want_tags,
                                  d_after=d_after, d_before=d_before, limit=limit,
                                  today=today, fb_weights=fb, sim_map=sim_map,
                                  rerank=rerank) if include_archive else []

        if full:
            for h in (*main_hits, *arch_hits):
                h.snippet = h.text
        res.events = main_hits
        res.archived_events = arch_hits

        # 归档文件（*.archive.md）：逐行匹配
        if ql and include_archive:
            for row in idx.all_lines("archive"):
                line = row["text"]
                sim = sim_map.get(row["id"], 0.0) if sim_map else 0.0
                kw = ql in line.lower()
                if not kw and sim < 0.42:
                    continue
                sc = _score(ql, terms, line, day=None, tags=[], today=today,
                            fb_weight=fb.get(row["id"], 0.0))
                if sc is None:
                    sc = sim * 10.0
                s = line.strip()
                if len(s) > DEFAULT_NOTE_SNIPPET:
                    s = s[:DEFAULT_NOTE_SNIPPET] + "…"
                res.archive_lines.append(LineHit(row["file"], row["line"], s, id=row["id"], score=sc))
            res.archive_lines.sort(key=lambda h: h.score, reverse=True)

        # notes/*.md：逐行匹配
        if ql and include_notes:
            for row in idx.all_lines("note"):
                line = row["text"]
                sim = sim_map.get(row["id"], 0.0) if sim_map else 0.0
                kw = ql in line.lower()
                if not kw and sim < 0.42:
                    continue
                sc = _score(ql, terms, line, day=None, tags=[], today=today,
                            fb_weight=fb.get(row["id"], 0.0))
                if sc is None:
                    sc = sim * 10.0
                s = line.strip()
                if len(s) > DEFAULT_NOTE_SNIPPET:
                    s = s[:DEFAULT_NOTE_SNIPPET] + "…"
                res.note_lines.append(LineHit(row["file"], row["line"], s, id=row["id"], score=sc))
            res.note_lines.sort(key=lambda h: h.score, reverse=True)

        # 小节（FACT.detail.md 等）：按节匹配
        if ql:
            for sec in idx.all_sections():
                body = sec["body"]
                sim = sim_map.get(sec["id"], 0.0) if sim_map else 0.0
                kw = ql in body.lower()
                if not kw and sim < 0.42:
                    continue
                sc = _score(ql, terms, sec["title"] + "\n" + body, day=None, tags=[],
                            today=today, fb_weight=fb.get(sec["id"], 0.0),
                            extra=1.0)
                if sc is None:
                    sc = sim * 10.0
                snippet = next((ln.strip() for ln in body.splitlines() if ql in ln.lower()), "")
                if not snippet:
                    snippet = sec["title"]
                if len(snippet) > 240:
                    snippet = snippet[:240] + "…"
                res.detail_sections.append(
                    SectionHit(sec["title"], snippet, line=sec["line"], id=sec["id"],
                               score=sc, name=sec["file"]))
            res.detail_sections.sort(key=lambda h: h.score, reverse=True)

        return res

    res = run(None)
    if ql and semantic and not _has_hits(res):
        try:
            from . import semantic as _sem
            emb = _sem.get_embedder()
            if emb is not None:
                sim_map = _sem.similarities(store, emb, q)
                if sim_map:
                    res = run(sim_map)
                    res.semantic_used = True
        except Exception:
            pass
    return res


# ── 取用反馈：校验 ID 当前是否仍对应某个有效条目 ──────────────────

def validate_entry_ids(store: MemoryStore, ids: list[str]) -> list[str]:
    """返回 ids 里当前无效 / 已失效的那些（顺序保留）。"""
    idx = indexdb.get_index(store)
    idx.refresh()
    valid = idx.valid_ids()
    return [x for x in ids if x not in valid]


def journal_count(store: MemoryStore) -> int:
    """主 JOURNAL 当前条数（从派生索引取，不必整份重读 JSONL）。"""
    idx = indexdb.get_index(store)
    idx.refresh()
    return idx.count_journal()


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
        out.append(f"找到 {len(res.events)} 条 JOURNAL 事件（按相关度）：")
        for h in res.events:
            tail = f"　（tags: {', '.join(h.tags)}）" if h.tags else ""
            out.append(f"[{h.ts}] {h.snippet}{tail}  [id: {h.id}]")
    else:
        q = (res.query or "").strip()
        out.append(f"JOURNAL 里没找到{'含 ' + repr(q) if q else '匹配记录'}（可能只在归档里，见下）")

    if res.archived_events:
        out.append(f"归档事件命中 {len(res.archived_events)} 条（JOURNAL.archive.jsonl，不进每次注入，按需 memory_read 读原文）：")
        for h in res.archived_events:
            tail = f"　（tags: {', '.join(h.tags)}）" if h.tags else ""
            out.append(f"[{h.ts}]（归档） {h.snippet}{tail}  [id: {h.id}]")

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

    if res.semantic_used:
        out.append("（本次检索含语义匹配：关键词没命中，以上结果由向量相似度兜底选出）")

    if any(h.id for h in res.events) or any(h.id for h in res.archived_events) \
            or any(h.id for h in res.archive_lines) or any(h.id for h in res.detail_sections) \
            or any(h.id for h in res.note_lines):
        out.append("（取用后可回调 memory_feedback(id=\"…\", verdict=\"used|modified|unused\") 回报；条目内容变了 ID 会失效）")

    return "\n".join(out)


def recall(store: MemoryStore, query: str = "", limit: int = 5,
           budget_chars: int = 1800) -> str:
    """一步取回最相关的几条记忆全文（带预算截断），适合开场/问题前回想。"""
    res = search(store, query=query, limit=max(1, int(limit or 5)), full=True)
    blocks: list[str] = []
    for h in res.events:
        blocks.append(f"[{h.ts}] {h.text}  [id: {h.id}]")
    for h in res.archived_events:
        blocks.append(f"[{h.ts}]（归档） {h.text}  [id: {h.id}]")
    for h in res.detail_sections[:limit]:
        blocks.append(f"[资料层·{h.title}] {h.snippet}  [id: {h.id}]")
    for h in res.note_lines[:limit]:
        blocks.append(f"[{h.name}:{h.line}] {h.text}  [id: {h.id}]")
    if not blocks:
        return _empty_reason(res, "", "", "")
    out: list[str] = []
    used = 0
    budget = max(200, int(budget_chars or 1800))
    for b in blocks:
        if out and used + len(b) > budget:
            break
        out.append(b[:budget])
        used += len(b) + 1
    suffix = "\n…（已按预算截断；更多用 memory_search 查）" if len(out) < len(blocks) else ""
    return f"相关记忆（{len(out)} 条，按相关度）：\n" + "\n".join(out) + suffix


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
            out.append(f"【FACT.md 目录】（{len(outline)} 节；读某一段用 memory_read(filename=\"FACT.md\", offset=L, limit=N)）")
            out.extend(outline[:60])
            if len(outline) > 60:
                out.append(f"  … 还有 {len(outline) - 60} 节")
        else:
            out.append("【FACT.md 目录】（未发现 ## 小节标题）")

    # 最近 JOURNAL（从派生索引取，不用每次重读 JSONL）
    idx = indexdb.get_index(store)
    idx.refresh()
    ev = [e for e in idx.all_events(include_archive=False) if e["kind"] == "journal"]
    entries = ev[:recent]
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
