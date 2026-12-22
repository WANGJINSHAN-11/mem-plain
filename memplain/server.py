#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
memory-mcp —— 本地纯文本长期记忆 MCP 服务器

作用：把一组纯文本记忆文件（FACT / JOURNAL / SOUL / USER / notes）暴露成 MCP 工具，
      任何支持 MCP 的客户端（Cherry Studio、DeepSeek Harness、Claude Desktop 等）接上就能读写。

记忆位置：默认 ~/memory，可用环境变量 MEMORY_DIR 覆盖。
传输方式：stdio（客户端启动本进程，通过标准输入输出收发 JSON-RPC）。
依赖：mcp >= 2.3.0（用的是 McpServer 新接口，mcp 1.x 的 FastMCP 不兼容）。

结构（v0.9.0 起）：
  store.py   存储层（路径白名单、原子写、备份、追加换行保护、跨进程写锁）
  indexdb.py 派生索引层（<记忆目录>/.index/memory.db，SQLite，增量刷新、可删可重建）
  index.py   检索层（打分 / 片段 / 渲染 / digest 摘要）
  server.py  本文件：MCP 工具薄层，只做参数校验和输出拼接

⚠️ 数据永远不离开本机 —— 本文件可以公开，记忆文件绝不上传。
"""

import contextlib
import difflib
import io as _io
import json
import sys
import threading
from datetime import datetime
from pathlib import Path

from mcp.server.mcpserver import MCPServer

from . import feedback as _feedback
from . import index as _index
from .store import MemoryStore, PathError, fmt_size, norm

# ─────────────────────────── 配置 ───────────────────────────
STORE = MemoryStore()
MEMORY_DIR: Path = STORE.root

# JOURNAL 的条数上限：超过就用 memory_archive_journal 把最老的挪进归档
# （瓶颈不在文件大小——搜 450KB 只要 6ms；瓶颈是每轮会话都要注入的"索引"，一条约 120 字符 ≈ 75 token）
JOURNAL_LIMIT = 600
# 归档时的保留条数下限：防 keep 传成 0/负数把 JOURNAL 一次剃光
JOURNAL_KEEP_MIN = 10

# 缩水闸门：新 FACT 小于 1KB 且旧的大于它 3 倍时，拒绝覆盖（防写坏/截断）
MIN_FACT_BYTES = 1024
SHRINK_RATIO = 3

# 巩固阈值：新事件与"今天的某条"内容相似度达到这个比例，就并进那条，不再新增
MERGE_SIMILARITY = 0.90

mcp = MCPServer("memory")


def _now() -> str:
    """当前时间，本地时区 ISO 格式（带 +08:00 偏移，例如 2026-10-25T00:39:01.601+08:00）。"""
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


# ── 巩固：今天已有高度相似的条目就并进去 ─────────────────────

def _merge_into_today(text: str, tags: list[str]) -> str | None:
    """返回提示文案；没有可合并的条目返回 None。

    只回看最前 500 行（JOURNAL 最新在前）、碰到更早的日期就停 —— 巩固的是“同一天里反复出现的事”。
    """
    jp = STORE.journal()
    if not jp.exists():
        return None
    today = datetime.now().date()
    lines = STORE.read_lines(jp)
    new_norm = norm(text)
    if not new_norm:
        return None

    best_i, best_ratio, best_entry = -1, 0.0, None
    for i in range(0, min(len(lines), 500)):
        try:
            e = json.loads(lines[i])
        except json.JSONDecodeError:
            continue
        if _index.day_of(e.get("ts", "")) != today:
            break
        old_norm = norm(str(e.get("text", "")))
        if not old_norm:
            continue
        if new_norm in old_norm:
            ratio = 1.0
        else:
            ratio = difflib.SequenceMatcher(None, old_norm, new_norm).ratio()
        if ratio > best_ratio:
            best_i, best_ratio, best_entry = i, ratio, e

    if best_entry is None or best_ratio < MERGE_SIMILARITY:
        return None

    old_text = str(best_entry.get("text", ""))
    if new_norm not in norm(old_text):
        best_entry["text"] = f"{old_text}；{text}"
    best_entry["tags"] = sorted({*(str(t) for t in (best_entry.get("tags") or [])), *tags})
    lines[best_i] = json.dumps(best_entry, ensure_ascii=False)

    bak = STORE.write_lines(jp, lines, newline="\n")
    return (
        f"已合并进今天的第 {best_i + 1} 行（相似度 {best_ratio:.0%}，未新增条目），"
        f"当前共 {len(lines)} 条" + (f"，备份：{bak}" if bak else "")
    )


# ── 追写记忆后，延迟重画脑图（失败静默）─────────────────────

_BRAIN_TIMER: "threading.Timer | None" = None
_BRAIN_LOCK = threading.Lock()


def _schedule_brain_rebuild(delay: float = 8.0) -> None:
    """追写记忆后，延迟一小会儿把脑图和星图重画一遍。

    8 秒内连续追加只重画一次（定时器重排），跑在守护线程里，不拖慢 append；
    生成失败静默吞掉——图是附属品，不能连累记忆写入。
    """
    global _BRAIN_TIMER

    def _run() -> None:
        try:
            from . import brain as _brain
            from . import starmap as _starmap

            for mod in (_brain, _starmap):
                mod.set_memory_dir(MEMORY_DIR)
                with contextlib.redirect_stdout(_io.StringIO()):
                    mod.main([])
        except Exception:
            pass

    with _BRAIN_LOCK:
        if _BRAIN_TIMER is not None:
            _BRAIN_TIMER.cancel()
        _BRAIN_TIMER = threading.Timer(delay, _run)
        _BRAIN_TIMER.daemon = True
        _BRAIN_TIMER.start()


# ─────────────────────────── 工具 ───────────────────────────

@mcp.tool(description=(
    "读取记忆文件。filename 默认 FACT.md；可传 FACT.detail.md（资料层）/ SOUL.md / USER.md / "
    "JOURNAL.jsonl / FACT.archive.md（归档）/ notes/<文件名>.md（手写笔记）。"
    "三种取法（按优先级）：tail>0 只返回最后 tail 行（JOURNAL 最新在前，返回最新 tail 条）；offset>0 或 limit>0 按行号读一段"
    "（offset 从 1 起，limit 最多几行；配合 memory_search 给的行号读归档最省 token）；"
    "都不给就整份返回。"
))
def memory_read(filename: str = "FACT.md", tail: int = 0, offset: int = 0, limit: int = 0) -> str:
    try:
        path = STORE.path(filename)
    except PathError as exc:
        return str(exc)
    if not path.exists():
        return f"文件不存在：{path}"
    name = str(filename).strip().replace("\\", "/")
    text = STORE.read_text(path)
    lines = text.splitlines()
    total = len(lines)
    if tail > 0:
        if name in ("JOURNAL.jsonl", "JOURNAL.archive.jsonl"):
            n = min(tail, total)
            return f"[{name} 第 1–{n} 行（最新 {n} 条）/ 共 {total} 行]\n" + "\n".join(lines[:n])
        start = max(1, total - tail + 1)
        return f"[{name} 第 {start}–{total} 行 / 共 {total} 行]\n" + "\n".join(lines[-tail:])
    if offset > 0 or limit > 0:
        start = max(1, offset or 1)
        if start > total:
            return f"{name} 只有 {total} 行，offset={start} 超出范围"
        end = total if limit <= 0 else min(total, start + limit - 1)
        return f"[{name} 第 {start}–{end} 行 / 共 {total} 行]\n" + "\n".join(lines[start - 1:end])
    return text


@mcp.tool(description=(
    "覆盖写入 FACT.md（长期记忆）。写入前会自动备份，并有缩水保护："
    "若新内容不足 1KB 且旧内容的三倍以上，则拒绝（防写坏）。"
))
def memory_update(content: str) -> str:
    with STORE.locked():
        fact = STORE.fact()
        old = STORE.read_text(fact) if fact.exists() else ""
        new_b, old_b = len(content.encode("utf-8")), len(old.encode("utf-8"))
        if new_b < MIN_FACT_BYTES and old_b > MIN_FACT_BYTES * SHRINK_RATIO:
            return (f"拒绝写入：新内容太小（{new_b} 字节），"
                    f"旧内容有 {old_b} 字节，疑似写坏/截断。"
                    f"确实要整篇覆盖，请直接编辑文件（写入前记得先备份）。")
        bak = STORE.write_text(fact, content)
    return f"已写入 FACT.md（{new_b} 字节）" + (f"，备份：{bak}" if bak else "")


@mcp.tool(description=(
    "往 JOURNAL.jsonl 最前面写入一条事件记录（最新在前）。tags 可选，是标签列表。"
    "默认先做「巩固」：如果今天已有条目与新内容相似度 ≥90%（或新内容被旧条目包含），"
    "就不再新增，而是把新信息并进那条（保留原时间戳、tags 取并集）。merge=False 可强制新增。"
))
def memory_append(text: str, tags: list[str] | None = None, merge: bool = True) -> str:
    text = (text or "").strip()
    if not text:
        return "拒绝：text 不能为空"
    tags = [str(t) for t in (tags or [])]
    with STORE.locked():
        merged = None
        if merge and STORE.journal().exists():
            merged = _merge_into_today(text, tags)
        if not merged:
            entry = {"ts": _now(), "tags": tags, "text": text}
            jp = STORE.journal()
            STORE.prepend_line(jp, json.dumps(entry, ensure_ascii=False))
            n = _index.journal_count(STORE)
            merged = f"已写入 JOURNAL 最前面（最新在前，当前共 {n} 条）"
    _schedule_brain_rebuild()
    return merged


@mcp.tool(description=(
    "在记忆里检索。默认同时搜 JOURNAL 事件、归档事件（JOURNAL.archive.jsonl）、"
    "归档文件（*.archive.md）、FACT 资料层（FACT.detail.md）和手写笔记（notes/*.md）。"
    "query 为空时只按 tag / 日期过滤 JOURNAL（= 列出某段时间的事）。"
    "tag 可写多个（逗号分隔），命中任一即可；after / before 用 YYYY-MM-DD（本地日期，含当天）。"
    "include_archive=False 只搜主 JOURNAL（不搜归档事件与归档文件）。"
    "有 query 时按相关度排序（关键词命中 × 新近度 × tag × 取用反馈），默认每条只给命中片段；"
    "full=True 给整条原文。query 为空时只按 tag / 日期过滤 JOURNAL（= 列出某段时间的事）。"
    "tag 可写多个（逗号分隔），命中任一即可；after / before 用 YYYY-MM-DD（本地日期，含当天）。"
    "每条命中都带一个 [id: …] 标识（内容或行号变了会自动失效），取用后可回调 memory_feedback 回报。"
    "排序 = 关键词命中 × 新近度 × tag × 取用反馈，再叠加语义相似度（装了向量模型时自动启用，"
    "语义近但文字不同的条目也能被捞到；semantic=False 关掉）。"
))
def memory_search(
    query: str = "",
    limit: int = 20,
    tag: str = "",
    after: str = "",
    before: str = "",
    include_archive: bool = True,
    include_notes: bool = True,
    full: bool = False,
    semantic: bool = True,
) -> str:
    res = _index.search(STORE, query=query, limit=limit, tag=tag, after=after, before=before,
                        include_archive=include_archive, include_notes=include_notes, full=full,
                        semantic=semantic)
    return _index.render_search(res, limit=limit, tag=tag, after=after, before=before)


@mcp.tool(description=(
    "一步取回最相关的几条记忆（默认 5 条、约 1800 字符预算，给原文不给片段）。"
    "适合开场或回答历史问题之前先回忆一下——比 memory_search 更省调用、更容易读。"
    "要过滤/分页/片段就换成 memory_search。"
))
def memory_recall(query: str = "", limit: int = 5, budget_chars: int = 1800) -> str:
    return _index.recall(STORE, query=query, limit=limit, budget_chars=budget_chars)


@mcp.tool(description=(
    "把 JOURNAL 里最老的条目搬进 JOURNAL.archive.jsonl。归档的条目不再进每轮会话注入的索引，"
    "但 memory_search 仍然能搜到（会标注「归档」）。默认保留最新 600 条；最少保留 10 条（防误传把 JOURNAL 剃光）；"
    "搬之前两个文件都先备份。"
))
def memory_archive_journal(keep: int = JOURNAL_LIMIT) -> str:
    with STORE.locked():
        return _archive_journal_locked(keep)


def _archive_journal_locked(keep: int) -> str:
    jp, ap = STORE.journal(), STORE.journal_archive()
    if not jp.exists():
        return "JOURNAL.jsonl 不存在，没东西可归档"
    keep = max(JOURNAL_KEEP_MIN, int(keep or JOURNAL_LIMIT))
    lines = [ln for ln in STORE.read_lines(jp) if ln.strip()]
    if len(lines) <= keep:
        return f"不用归档：JOURNAL 现有 {len(lines)} 条，未超过上限 {keep} 条"

    old, keep_lines = lines[keep:], lines[:keep]
    bak_j = STORE.backup(jp)
    bak_a = STORE.backup(ap)

    seen: set[tuple[str, str]] = set()
    if ap.exists():
        for ln in STORE.read_lines(ap):
            try:
                e = json.loads(ln)
                seen.add((str(e.get("ts", "")), str(e.get("text", ""))[:80]))
            except json.JSONDecodeError:
                seen.add(("", ln.strip()[:80]))

    new_lines: list[str] = []
    for ln in old:
        try:
            e = json.loads(ln)
            key = (str(e.get("ts", "")), str(e.get("text", ""))[:80])
        except json.JSONDecodeError:
            key = ("", ln.strip()[:80])
        if key in seen:
            continue
        seen.add(key)
        new_lines.append(ln)
    # 追加到归档文件末尾（归档同样最新在前；这批更旧，落在末尾）
    STORE.append_lines(ap, new_lines)
    # 主 JOURNAL 原子重写
    STORE.write_lines(jp, keep_lines, backup=False, newline="\n")

    arch_size = fmt_size(ap.stat().st_size) if ap.exists() else "0 B"
    baks = "、".join(x for x in (bak_j, bak_a) if x)
    return (f"已归档 {len(new_lines)} 条（从最老的 {len(old)} 条里搬），JOURNAL 现在 {len(keep_lines)} 条；"
            f"归档文件：{arch_size}" + (f"；备份：{baks}" if baks else ""))


@mcp.tool(description=(
    "记忆体检（只读）：返回各记忆文件的体积、行数/条数、最后修改时间与距今天数，"
    "JOURNAL 的首末时间与今日新增条数，以及备份文件占用。"
    "适合在整理记忆前、或回答「你记不记得某件事」之前先看整体状态——"
    "它只量尺寸，不判断内容重要性、不动任何文件。"
))
def memory_stats() -> str:
    if not MEMORY_DIR.exists():
        return f"记忆目录不存在：{MEMORY_DIR}"

    now = datetime.now()
    today = now.date()
    out = [f"记忆目录：{MEMORY_DIR}"]
    hints: list[str] = []
    ap = STORE.journal_archive()

    names = ["FACT.md", "FACT.detail.md", "USER.md", "SOUL.md", "JOURNAL.jsonl"]
    if ap.exists():
        names.append(ap.name)
    names += [p.name for p in STORE.archive_files()]
    for name in names:
        path = MEMORY_DIR / name
        if not path.exists():
            out.append(f"{name}：不存在")
            continue
        size = path.stat().st_size
        text = STORE.read_text(path)

        if name in ("JOURNAL.jsonl", ap.name):
            lines = text.splitlines()
            first_ts = last_ts = "?"
            today_n = 0
            first_dt = last_dt = None
            for ln in lines:
                try:
                    entry = json.loads(ln)
                except json.JSONDecodeError:
                    continue
                ts = str(entry.get("ts", ""))
                if not ts:
                    continue
                try:
                    dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
                except ValueError:
                    continue
                if first_dt is None or dt < first_dt:
                    first_dt, first_ts = dt, ts
                if last_dt is None or dt > last_dt:
                    last_dt, last_ts = dt, ts
                if dt.astimezone().date() == today:
                    today_n += 1
            out.append(
                f"{name}：{fmt_size(size)}，{len(lines)} 条，"
                f"今日新增 {today_n} 条，{first_ts[:10]} → {last_ts[:10]}"
            )
            if name == "JOURNAL.jsonl":
                if len(lines) > JOURNAL_LIMIT:
                    hints.append(
                        f"JOURNAL 已到 {len(lines)} 条（上限 {JOURNAL_LIMIT} 条）——旧事件该归档了，"
                        f"调 memory_archive_journal 即可（会先从最新 {JOURNAL_LIMIT} 条之外搬走）"
                    )
                elif len(lines) > JOURNAL_LIMIT * 0.9:
                    hints.append(f"JOURNAL 已到 {len(lines)} 条，接近上限 {JOURNAL_LIMIT} 条")
        else:
            n_lines = text.count("\n") + (1 if text and not text.endswith("\n") else 0)
            mtime = datetime.fromtimestamp(path.stat().st_mtime)
            out.append(
                f"{name}：{fmt_size(size)}，{n_lines} 行，"
                f"改于 {mtime:%Y-%m-%d %H:%M}（{(now - mtime).days} 天前）"
            )
            if name == "FACT.md" and size > 60 * 1024:
                hints.append(f"FACT 已到 {fmt_size(size)}（新会话要整份注入），可考虑归档旧段落")

    notes = STORE.note_files()
    if notes:
        total_n = sum(p.stat().st_size for p in notes)
        latest = max(notes, key=lambda p: p.stat().st_mtime)
        out.append(f"notes/：{len(notes)} 篇，共 {fmt_size(total_n)}，最新 {latest.name}")

    fb = _feedback.feedback_stats(MEMORY_DIR)
    if fb["total"]:
        last = str(fb["last_feedback_at"] or "?")[:10]
        out.append(f"取用反馈：{fb['total']} 条（used {fb['used']} / modified {fb['modified']} / "
                   f"unused {fb['unused']}），最近 {last}")
    else:
        out.append("取用反馈：0 条")

    baks = [p for p in MEMORY_DIR.iterdir() if p.is_file() and ".bak" in p.name]
    if baks:
        total = sum(p.stat().st_size for p in baks)
        out.append(f"备份文件：{len(baks)} 个，共 {fmt_size(total)}")

    if hints:
        out.append("提示：" + "；".join(hints))
    else:
        out.append("提示：各文件体积正常")
    return "\n".join(out)


@mcp.tool(description=(
    "把整个记忆目录画成一张图，生成单文件自包含 HTML（CSS/JS 全内嵌，双击即看，不联网、不装任何依赖）。"
    "style='neuron'（默认）= 神经元网络：FACT 每个小节是一个胞体，JOURNAL 标签按「同条事件里一起出现」"
    "连成突触簇，事件把标签串成纤维，脉冲沿纤维传导并点亮胞体，标签亮度由记忆曲线 S 决定（越久越淡但不消失）；"
    "style='star' = 同一份数据的星图布局。图里有交互：拖动平移、滚轮缩放、悬停看提示、点击看原文。"
    "默认写到 <MEMORY_DIR>/记忆脑图.html（star 为 记忆地图.html）。"
))
def memory_brain(style: str = "neuron") -> str:
    from . import brain as _brain
    from . import starmap as _starmap

    mod = _starmap if str(style).strip().lower().startswith("star") else _brain
    label = "记忆地图（星图）" if mod is _starmap else "记忆脑图（神经元）"
    mod.set_memory_dir(MEMORY_DIR)
    buf = _io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            out = mod.main([])
    except Exception as exc:  # 生成失败不该把 MCP 连接弄挂
        return f"{label}生成失败：{type(exc).__name__}: {exc}"
    if out is None:
        out = MEMORY_DIR / ("记忆地图.html" if mod is _starmap else "记忆脑图.html")
    tail = "\n".join(buf.getvalue().strip().splitlines()[-3:])
    size = fmt_size(out.stat().st_size) if out.exists() else "?"
    return f"{label}已生成：{out}（{size}）\n{tail}"


@mcp.tool(description=(
    "记忆摘要（开场 / 上下文被压缩后回顾用）：一页给出 FACT.md 的小节目录（带行号）、"
    "最近 N 条 JOURNAL 事件、notes/ 里的手写笔记列表。只读，约几百 token。"
    "拿到行号后用 memory_read(filename=\"FACT.md\", offset=行号, limit=行数) 读详情。"
))
def memory_digest(recent: int = 10) -> str:
    return _index.digest(STORE, recent=recent)


@mcp.tool(description=(
    "取用反馈：回报 memory_search 命中的条目里，哪些真的被用上了（知识工程闭环的最后一环）。"
    "verdict 只能是 used（用了）/ modified（改了再用）/ unused（没用上）。"
    "id 传一条，ids 传多条；ID 必须是 memory_search 结果里 [id: …] 的原样值。"
    "只追加写 <记忆目录>/feedback.jsonl（不碰任何记忆正文、不进注入、不影响搜索排序）。"
    "ID 会按条目当前内容与位置校验：内容或行号变了 ID 就失效，整批无效时一条都不写。"
))
def memory_feedback(verdict: str, id: str = "", ids: list[str] | None = None,
                    note: str = "", query: str = "") -> str:
    v = str(verdict or "").strip().lower()
    if v not in _feedback.VALID_VERDICTS:
        return f"拒绝：verdict 只能是 used / modified / unused，收到 {verdict!r}"
    raw = ([str(id).strip()] if id else []) + [str(x).strip() for x in (ids or [])]
    if not raw:
        return "拒绝：id 和 ids 不能同时为空"
    if any(not x for x in raw):
        return "拒绝：id/ids 里不能有空字符串"
    uniq = list(dict.fromkeys(raw))
    invalid = _index.validate_entry_ids(STORE, uniq)
    if invalid:
        shown = "；".join(invalid[:5]) + ("…" if len(invalid) > 5 else "")
        return f"拒绝：{len(invalid)} 个 id 当前无效或已失效（整批未写入）：{shown}"
    records = [_feedback.build_feedback_record(mid, v, query=query, note=note) for mid in uniq]
    n = _feedback.append_feedback(STORE.root, records)
    return f"已记录 {n} 条取用反馈（verdict={v}，id 已按当前内容校验通过）"


def main() -> None:
    if not MEMORY_DIR.exists():
        print(f"警告：记忆目录不存在 {MEMORY_DIR}，已自动创建（空的记忆）。", file=sys.stderr)
        MEMORY_DIR.mkdir(parents=True, exist_ok=True)
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
