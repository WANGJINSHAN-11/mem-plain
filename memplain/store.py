#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""memplain.store —— 存储层。

所有对记忆目录的读写都从这一层过：
- 路径集中管理（FACT / JOURNAL / 归档 / notes/*.md），读路径有白名单
- 写入先备份、再原子替换（tmp + os.replace + fsync），写一半断电也不会留半个文件
- 追加 JSONL 时保证上一行有换行——防「两条 JSON 粘在一行」那种损坏；
- JOURNAL 约定**最新在前**：新事件用 prepend_lines 插到最前
- 时间 / 日期的解析统一在这里（旧格式 Z 结尾和带 +08:00 偏移都能读）

这一层不碰 MCP、不碰输出格式；server.py 和 index.py 都只调它。
"""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import threading
import time
from datetime import date, datetime
from pathlib import Path

# 默认记忆目录：环境变量优先，否则 ~/memory
DEFAULT_DIR = Path.home() / "memory"

# memory_read 可直接读的普通文件（notes/ 目录另外走 path()）
READABLE = {
    "FACT.md",
    "FACT.detail.md",
    "FACT.archive.md",
    "JOURNAL.jsonl",
    "JOURNAL.archive.jsonl",
    "SOUL.md",
    "USER.md",
}


class PathError(ValueError):
    """读路径不在允许范围内（防越权读别的文件）。"""


def fmt_size(n: int) -> str:
    """字节数转人读格式。"""
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n / 1024:.1f} KB"
    return f"{n / 1024 / 1024:.2f} MB"


def parse_day(s: str) -> date | None:
    """把 YYYY-MM-DD / YYYY/MM/DD 解析成本地日期；空串或非法返回 None。"""
    s = (s or "").strip()
    if not s:
        return None
    try:
        return datetime.strptime(s.replace("/", "-"), "%Y-%m-%d").date()
    except ValueError:
        return None


def day_of(ts: str) -> date | None:
    """JOURNAL 里的时间戳（给外部消费方保留本地日期）→ 本地日期。"""
    try:
        return datetime.fromisoformat(str(ts).replace("Z", "+00:00")).astimezone().date()
    except (ValueError, TypeError):
        return None


class MemoryStore:
    """一个记忆目录。所有读写在这里收口。"""

    def __init__(self, root: str | os.PathLike | None = None) -> None:
        self.root = Path(root) if root is not None else Path(os.environ.get("MEMORY_DIR") or DEFAULT_DIR)
        self._lock = threading.RLock()
        self._tstate = threading.local()
        self._lockfile = self.root / ".memory.lock"

    # ── 进程间锁 ──────────────────────────────────────────
    # 同一台机器上可能有多个进程同时写这份记忆（DSH、Cherry、计划任务、同步脚本）。
    # 写入都是「读-改-写」（合并、归档、重建索引），只靠进程内 RLock 挡不住别的进程。
    # 这里用一把锁文件：同线程可重入，跨线程/跨进程互斥。

    @contextlib.contextmanager
    def locked(self, timeout: float = 15.0):
        """跨进程写锁；同一线程内嵌套调用可重入。"""
        with self._lock:
            depth = getattr(self._tstate, "depth", 0)
            if depth == 0:
                self.root.mkdir(parents=True, exist_ok=True)
                fh = open(self._lockfile, "a+b")
                try:
                    self._acquire_file_lock(fh, timeout)
                except BaseException:
                    fh.close()
                    raise
                self._tstate.fh = fh
            self._tstate.depth = depth + 1
            try:
                yield
            finally:
                self._tstate.depth -= 1
                if self._tstate.depth == 0:
                    fh = self._tstate.fh
                    self._tstate.fh = None
                    try:
                        self._release_file_lock(fh)
                    finally:
                        fh.close()

    @staticmethod
    def _acquire_file_lock(fh, timeout: float) -> None:
        deadline = time.time() + timeout
        if os.name == "nt":
            import msvcrt
            if os.fstat(fh.fileno()).st_size == 0:
                fh.write(b"\n")
                fh.flush()
            while True:
                try:
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                    return
                except OSError:
                    if time.time() >= deadline:
                        raise TimeoutError(f"等待记忆写锁超时（{timeout:.0f}s）：{fh.name}")
                    time.sleep(0.05)
        else:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)

    @staticmethod
    def _release_file_lock(fh) -> None:
        try:
            if os.name == "nt":
                import msvcrt
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass

    # ── 路径 ──────────────────────────────────────────────

    def path(self, filename: str) -> Path:
        """把内存里的文件名解析成绝对路径；越权/非法一律抛 PathError。"""
        raw = str(filename or "").strip().replace("\\", "/")
        if not raw:
            raise PathError("拒绝：文件名为空")
        rel = Path(raw)
        if rel.is_absolute() or ".." in rel.parts:
            raise PathError(f"拒绝：只能读记忆目录里的文件，收到的是 {filename!r}")
        if rel.parts[0] == "notes":
            if len(rel.parts) < 2:
                raise PathError("拒绝：notes/ 后面要写文件名")
            base = (self.root / "notes").resolve()
            target = (self.root / "notes" / Path(*rel.parts[1:])).resolve()
            if base not in target.parents:
                raise PathError(f"拒绝：只能读 notes/ 目录里的文件，收到的是 {filename!r}")
            if target.suffix.lower() != ".md":
                raise PathError("拒绝：notes/ 里只读 .md 文件")
            return target
        if raw not in READABLE:
            raise PathError(f"拒绝：只能读 {sorted(READABLE)} 或 notes/*.md，收到的是 {filename!r}")
        return self.root / raw

    def fact(self) -> Path:
        return self.root / "FACT.md"

    def detail(self) -> Path:
        return self.root / "FACT.detail.md"

    def journal(self) -> Path:
        return self.root / "JOURNAL.jsonl"

    def journal_archive(self) -> Path:
        return self.root / "JOURNAL.archive.jsonl"

    def archive_files(self) -> list[Path]:
        """记忆目录里的归档文件（`*.archive.md`，按名字排序）。"""
        if not self.root.exists():
            return []
        return sorted(self.root.glob("*.archive.md"))

    def note_files(self) -> list[Path]:
        """notes/ 下手写笔记（*.md，按名字排序）。"""
        notes = self.root / "notes"
        if not notes.is_dir():
            return []
        return sorted(p for p in notes.glob("*.md") if p.is_file())

    # ── 读 ────────────────────────────────────────────────

    def read_text(self, path: Path) -> str:
        return path.read_text(encoding="utf-8", errors="replace")

    def read_lines(self, path: Path) -> list[str]:
        return self.read_text(path).splitlines()

    # ── 写 ────────────────────────────────────────────────

    def backup(self, path: Path) -> str | None:
        """写入前先备份（文件名带日期）。返回备份路径，没写成功返回 None。"""
        if not path.exists():
            return None
        bak = path.with_suffix(path.suffix + f".bak-{datetime.now():%Y%m%d-%H%M%S}")
        shutil.copy2(path, bak)
        return str(bak)

    def _atomic_write(self, path: Path, text: str, newline: str | None = None) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        with open(tmp, "w", encoding="utf-8", newline=newline) as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)

    def write_text(self, path: Path, text: str, *, backup: bool = True, newline: str | None = None) -> str | None:
        """原子写整份文本。返回备份路径（没备份时 None）。"""
        with self.locked():
            bak = self.backup(path) if backup else None
            self._atomic_write(path, text, newline=newline)
            return bak

    def write_lines(self, path: Path, lines: list[str], *, backup: bool = True, newline: str = "\n") -> str | None:
        """原子写整个行列表（每行一个换行，不写多余空行）。"""
        text = "\n".join(lines) + ("\n" if lines else "")
        return self.write_text(path, text, backup=backup, newline=newline)

    def append_lines(self, path: Path, lines: list[str]) -> None:
        """原子追加若干行；文件末尾缺换行时先补一个，防止两行 JSON 粘连。"""
        lines = [str(ln).rstrip("\r\n") for ln in lines if str(ln).strip()]
        if not lines:
            return
        with self.locked():
            path.parent.mkdir(parents=True, exist_ok=True)
            need_nl = False
            if path.exists() and path.stat().st_size > 0:
                with path.open("rb") as f:
                    f.seek(-1, os.SEEK_END)
                    need_nl = f.read(1) != b"\n"
            with path.open("a", encoding="utf-8", newline="\n") as f:
                if need_nl:
                    f.write("\n")
                f.write("\n".join(lines) + "\n")

    def append_line(self, path: Path, line: str) -> None:
        self.append_lines(path, [line])

    def prepend_lines(self, path: Path, lines: list[str]) -> None:
        """原子把若干行插到文件最前面（JOURNAL 约定最新在前）。"""
        lines = [str(ln).rstrip("\r\n") for ln in lines if str(ln).strip()]
        if not lines:
            return
        with self.locked():
            path.parent.mkdir(parents=True, exist_ok=True)
            old = path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""
            self._atomic_write(path, "\n".join(lines) + "\n" + old, newline="\n")

    def prepend_line(self, path: Path, line: str) -> None:
        self.prepend_lines(path, [line])


# 小工具：归一化（巩固相似度用）
def norm(s: str) -> str:
    """小写 + 去掉空白与标点，只留比对用的“字”。"""
    return re.sub(r"[\s\W_]+", "", s.lower())
