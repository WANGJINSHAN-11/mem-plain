#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""memplain.indexdb —— 派生索引层（SQLite）。

真源永远是记忆目录里的纯文本文件；`<记忆目录>/.index/memory.db` 只是由它们
派生出来的缓存，随时可删可重建（建出来的行完全确定，ID 都是内容指纹）：

- sources 表记每个文件的 (mtime_ns, size)，命中就不重读；变了才重解析那一个文件
- events：JOURNAL 事件（主 JOURNAL + 归档事件）
- sections：FACT 详情 / *.archive.md 等 Markdown 小节（按 `## ` 切）
- lines：notes/*.md 与 *.archive.md 的逐行文本（逐行命中、带行号）
- 所有可检索条目都带稳定 ID（make_entry_id），取用反馈按它校验

这一层不碰 MCP、不碰输出格式；打分、片段、渲染留在 index.py。
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import threading
import urllib.parse
from datetime import date

from .store import MemoryStore, day_of

ID_VERSION = "v2"

# 来源类型 → 条目 ID 里的短码
_ID_CODES = {
    "journal": "j",
    "journal_archive": "ja",
    "fact": "f",
    "detail": "d",
    "archive": "a",
    "note": "n",
}

# .index/memory.db 的 schema 版本：结构变了就 +1，旧库会自动删表重建（纯缓存，删了不心疼）
# v2：条目 ID 去掉行号（v1 → v2），旧库里存的是 v1 ID，必须重建
SCHEMA_VERSION = 2


def _fingerprint(text: str) -> str:
    """条目内容指纹（sha256 前 16 位）。换行统一成 \\n，其余原样。"""
    norm_text = str(text).replace("\r\n", "\n").replace("\r", "\n")
    return hashlib.sha256(norm_text.encode("utf-8", errors="replace")).hexdigest()[:16]


def make_entry_id(kind: str, path: str, line: int, content: str) -> str:
    """稳定、可校验的条目 ID：v2:<码>:<相对路径>:<内容指纹>。

    不含行号——JOURNAL 最新在前，头部插一条会让所有行号 +1，旧 ID 就全失效了。
    内容变了 ID 才变，避免错认到同位置的新内容。line 参数保留只为兼容调用方。
    """
    code = _ID_CODES[kind]
    quoted = urllib.parse.quote(str(path).replace("\\", "/"), safe="/._-")
    return f"{ID_VERSION}:{code}:{quoted}:{_fingerprint(content)}"


def _event_canonical(entry: dict | None, raw_line: str) -> str:
    """JOURNAL 事件参与指纹计算的规范文本（ts + 排序后的 tags + text）。"""
    if not isinstance(entry, dict):
        return raw_line
    tags = sorted(str(t) for t in (entry.get("tags") or []))
    return json.dumps(
        {"ts": str(entry.get("ts", "")), "tags": tags, "text": str(entry.get("text", ""))},
        ensure_ascii=False, sort_keys=True,
    )


def journal_event_id(kind: str, path_name: str, line_no: int,
                     raw_line: str, entry: dict | None) -> str:
    return make_entry_id(kind, path_name, line_no, _event_canonical(entry, raw_line))


def detail_sections(dtxt: str):
    """把 Markdown 按 `## ` 切节，产出 (起始行号, 标题, 节正文行列表, 节纯文本)。

    节纯文本 = 标题行 + "\\n" + 节内容（不含 `## ` 前缀），与原检索口径一致。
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


# ─────────────────────────── 数据库 ───────────────────────────

_SCHEMA = """
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT);

CREATE TABLE IF NOT EXISTS sources (
    path       TEXT PRIMARY KEY,
    mtime_ns   INTEGER NOT NULL,
    size       INTEGER NOT NULL,
    kind       TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
    file       TEXT NOT NULL,
    line       INTEGER NOT NULL,
    kind       TEXT NOT NULL,
    ts         TEXT NOT NULL,
    day        TEXT,
    tags       TEXT NOT NULL,
    text       TEXT NOT NULL,
    entry_id   TEXT NOT NULL,
    PRIMARY KEY (file, line)
);
CREATE INDEX IF NOT EXISTS idx_events_day ON events(day);

CREATE TABLE IF NOT EXISTS sections (
    file       TEXT NOT NULL,
    line       INTEGER NOT NULL,
    kind       TEXT NOT NULL,
    title      TEXT NOT NULL,
    body       TEXT NOT NULL,
    entry_id   TEXT NOT NULL,
    PRIMARY KEY (file, line)
);

CREATE TABLE IF NOT EXISTS lines (
    file       TEXT NOT NULL,
    line       INTEGER NOT NULL,
    kind       TEXT NOT NULL,
    text       TEXT NOT NULL,
    entry_id   TEXT NOT NULL,
    PRIMARY KEY (file, line)
);
CREATE INDEX IF NOT EXISTS idx_lines_kind ON lines(kind);
"""

_INDEXES: dict[str, "MemoryIndex"] = {}
_INDEXES_GUARD = threading.Lock()


def get_index(store: MemoryStore) -> "MemoryIndex":
    """按记忆目录拿一个进程内复用的索引对象。"""
    key = str(store.root)
    with _INDEXES_GUARD:
        idx = _INDEXES.get(key)
        if idx is None:
            idx = MemoryIndex(store)
            _INDEXES[key] = idx
        return idx


class MemoryIndex:
    """一个记忆目录的派生索引。线程安全（一把 RLock 串行化数据库访问）。"""

    def __init__(self, store: MemoryStore) -> None:
        self.store = store
        self.dir = store.root / ".index"
        self.path = self.dir / "memory.db"
        self.lock = threading.RLock()
        self._cache: dict[tuple, object] = {}
        self._sources_snapshot: tuple | None = None
        self.dir.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(self.path), timeout=15.0, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        try:
            self.db.execute("PRAGMA busy_timeout = 15000")
            self.db.execute("PRAGMA journal_mode = WAL")
        except sqlite3.OperationalError:
            pass
        self._init_schema()

    # ── schema ────────────────────────────────────────────

    def _init_schema(self) -> None:
        with self.lock:
            cur = self.db.execute("SELECT name FROM sqlite_master WHERE type='table'")
            tables = {r[0] for r in cur.fetchall()}
            ver = None
            if "kv" in tables:
                row = self.db.execute("SELECT value FROM kv WHERE key='schema_version'").fetchone()
                ver = row[0] if row else None
            if ver is not None and ver != str(SCHEMA_VERSION):
                # 结构变了：纯缓存，直接删表重建
                for t in ("events", "sections", "lines", "sources", "kv"):
                    self.db.execute(f"DROP TABLE IF EXISTS {t}")
                tables = set()
            self.db.executescript(_SCHEMA)
            self.db.execute(
                "INSERT OR REPLACE INTO kv(key, value) VALUES ('schema_version', ?)",
                (str(SCHEMA_VERSION),),
            )
            self.db.commit()

    # ── 需要扫描的文件清单 ─────────────────────────────────

    def _wanted(self) -> list[tuple[str, str, object]]:
        """返回 [(相对路径, 记录类型, Path)]：JOURNAL / 归档事件 / 小节 / 逐行文本。"""
        s = self.store
        out: list[tuple[str, str, object]] = []
        out.append((s.journal().name, "journal", s.journal()))
        out.append((s.journal_archive().name, "journal_archive", s.journal_archive()))
        if s.detail().exists():
            out.append((s.detail().name, "detail", s.detail()))
        for f in s.archive_files():
            out.append((f.name, "archive", f))
        for f in s.note_files():
            out.append((f"notes/{f.name}", "note", f))
        return out

    # ── 解析 ──────────────────────────────────────────────

    def _parse_journal(self, rel: str, kind: str, text: str):
        rows = []
        for lineno, line in enumerate(text.splitlines(), 1):
            if not line.strip():
                continue
            try:
                e = json.loads(line)
                if not isinstance(e, dict):
                    raise ValueError
            except (json.JSONDecodeError, ValueError):
                rows.append((rel, lineno, kind, "", None, "[]", line,
                             journal_event_id(kind, rel, lineno, line, None)))
                continue
            ts = str(e.get("ts", ""))
            tags = [str(t) for t in (e.get("tags") or [])]
            body = str(e.get("text", ""))
            d = day_of(ts)
            rows.append((
                rel, lineno, kind, ts, d.isoformat() if d else None,
                json.dumps(tags, ensure_ascii=False), body,
                journal_event_id(kind, rel, lineno, line, e),
            ))
        return rows

    def _parse_detail(self, rel: str, text: str):
        rows = []
        for start_line, title, _body_lines, sec_text in detail_sections(text):
            rows.append((rel, start_line, "detail", title, sec_text,
                         make_entry_id("detail", rel, start_line, sec_text)))
        return rows

    def _parse_lines(self, rel: str, kind: str, text: str, id_kind: str):
        rows = []
        for lineno, line in enumerate(text.splitlines(), 1):
            if not line.strip():
                continue
            rows.append((rel, lineno, kind, line,
                         make_entry_id(id_kind, rel, lineno, line)))
        return rows

    # ── 刷新 ──────────────────────────────────────────────

    def refresh(self) -> bool:
        """增量刷新：只重解析 mtime/size 变了的文件。返回是否有变化。"""
        with self.lock:
            wanted = self._wanted()
            existing = {f: (m, s) for f, m, s in
                        self.db.execute("SELECT path, mtime_ns, size FROM sources").fetchall()}
            seen = set()
            changed = False
            for rel, kind, path in wanted:
                try:
                    st = path.stat()
                except OSError:
                    continue
                seen.add(rel)
                if existing.get(rel) == (st.st_mtime_ns, st.st_size):
                    continue
                try:
                    text = path.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                self._replace_file(rel, kind, text)
                self.db.execute(
                    "INSERT OR REPLACE INTO sources(path, mtime_ns, size, kind) VALUES (?,?,?,?)",
                    (rel, st.st_mtime_ns, st.st_size, kind),
                )
                changed = True
            for rel in existing.keys() - seen:
                self._delete_file(rel)
                self.db.execute("DELETE FROM sources WHERE path = ?", (rel,))
                changed = True
            if changed:
                self.db.commit()
            snap = tuple(self.db.execute(
                "SELECT path, mtime_ns, size FROM sources ORDER BY path").fetchall())
            if changed or snap != self._sources_snapshot:
                self._cache.clear()
                self._sources_snapshot = snap
            return changed

    def _delete_file(self, rel: str) -> None:
        self.db.execute("DELETE FROM events WHERE file = ?", (rel,))
        self.db.execute("DELETE FROM sections WHERE file = ?", (rel,))
        self.db.execute("DELETE FROM lines WHERE file = ?", (rel,))

    def _replace_file(self, rel: str, kind: str, text: str) -> None:
        self._delete_file(rel)
        if kind in ("journal", "journal_archive"):
            rows = self._parse_journal(rel, kind, text)
            self.db.executemany(
                "INSERT OR REPLACE INTO events(file, line, kind, ts, day, tags, text, entry_id) "
                "VALUES (?,?,?,?,?,?,?,?)", rows)
        elif kind == "detail":
            rows = self._parse_detail(rel, text)
            self.db.executemany(
                "INSERT OR REPLACE INTO sections(file, line, kind, title, body, entry_id) "
                "VALUES (?,?,?,?,?,?)", rows)
        elif kind == "archive":
            rows = self._parse_lines(rel, "archive", text, "archive")
            self.db.executemany(
                "INSERT OR REPLACE INTO lines(file, line, kind, text, entry_id) VALUES (?,?,?,?,?)",
                rows)
        elif kind == "note":
            rows = self._parse_lines(rel, "note", text, "note")
            self.db.executemany(
                "INSERT OR REPLACE INTO lines(file, line, kind, text, entry_id) VALUES (?,?,?,?,?)",
                rows)

    # ── 查询 ──────────────────────────────────────────────

    def all_events(self, include_archive: bool = True) -> list[dict]:
        key = ("events", bool(include_archive))
        with self.lock:
            cached = self._cache.get(key)
            if cached is not None:
                return cached
            if include_archive:
                cur = self.db.execute(
                    "SELECT * FROM events ORDER BY file, line")
            else:
                cur = self.db.execute(
                    "SELECT * FROM events WHERE kind = 'journal' ORDER BY file, line")
            rows = cur.fetchall()
            out = []
            for r in rows:
                try:
                    tags = json.loads(r["tags"])
                except (json.JSONDecodeError, TypeError):
                    tags = []
                tags = [str(t) for t in tags]
                text = r["text"]
                out.append({
                    "file": r["file"], "line": r["line"], "kind": r["kind"],
                    "ts": r["ts"], "day": r["day"], "tags": tags,
                    "text": text, "id": r["entry_id"],
                    # 预热好的小写副本，打分时不再每次 lower()
                    "low": (text + " " + " ".join(tags)).lower(),
                    "tagl": [t.lower() for t in tags],
                })
            self._cache[key] = out
            return out

    def all_lines(self, kind: str) -> list[dict]:
        key = ("lines", kind)
        with self.lock:
            cached = self._cache.get(key)
            if cached is not None:
                return cached
            rows = self.db.execute(
                "SELECT * FROM lines WHERE kind = ? ORDER BY file, line", (kind,)).fetchall()
            out = [{"file": r["file"], "line": r["line"], "kind": r["kind"],
                    "text": r["text"], "id": r["entry_id"]} for r in rows]
            self._cache[key] = out
            return out

    def all_sections(self) -> list[dict]:
        key = ("sections",)
        with self.lock:
            cached = self._cache.get(key)
            if cached is not None:
                return cached
            rows = self.db.execute("SELECT * FROM sections ORDER BY file, line").fetchall()
            out = [{"file": r["file"], "line": r["line"], "kind": r["kind"],
                    "title": r["title"], "body": r["body"], "id": r["entry_id"]} for r in rows]
            self._cache[key] = out
            return out

    def count_journal(self) -> int:
        with self.lock:
            r = self.db.execute(
                "SELECT COUNT(*) FROM events WHERE kind = 'journal'").fetchone()
        return int(r[0])

    def valid_ids(self) -> set[str]:
        """当前所有可被搜索命中的条目 ID 集合（取用反馈校验用）。"""
        with self.lock:
            ids = {r[0] for r in self.db.execute("SELECT entry_id FROM events")}
            ids |= {r[0] for r in self.db.execute("SELECT entry_id FROM sections")}
            ids |= {r[0] for r in self.db.execute("SELECT entry_id FROM lines")}
        return ids
