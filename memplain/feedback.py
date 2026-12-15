#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""memplain.feedback —— 取用反馈层。

知识工程闭环的第四环：搜索（取用）之后，调用方回报这条记忆有没有被用上。
反馈**只追加**写进 `<记忆目录>/feedback.jsonl`，一行一条 JSON，不碰任何记忆正文；
不进入 memory_search / memory_digest / memory_brain 的扫描范围。

写法是纯标准库的「线程锁 + 跨进程文件锁」：Windows 用 msvcrt.locking，
POSIX 用 fcntl.flock，锁文件是 feedback.jsonl.lock（只在真正写入时创建）。
"""

from __future__ import annotations

import contextlib
import json
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

FEEDBACK_FILENAME = "feedback.jsonl"
LOCK_FILENAME = "feedback.jsonl.lock"
FEEDBACK_VERSION = 1
VALID_VERDICTS = ("used", "modified", "unused")
LOCK_TIMEOUT = 10.0

_LOCKS: dict[str, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()


def feedback_path(root) -> Path:
    return Path(root) / FEEDBACK_FILENAME


def _thread_lock(root: Path) -> threading.Lock:
    key = str(Path(root).resolve())
    with _LOCKS_GUARD:
        lock = _LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _LOCKS[key] = lock
        return lock


@contextlib.contextmanager
def _file_lock(root: Path):
    """线程内 + 跨进程的互斥锁。只在需要读写日志的调用里用（不会自己建日志）。"""
    root = Path(root)
    tlock = _thread_lock(root)
    with tlock:
        root.mkdir(parents=True, exist_ok=True)
        lock_file = root / LOCK_FILENAME
        fh = open(lock_file, "a+b")
        try:
            if os.name == "nt":
                import msvcrt

                # Windows 锁的是字节区间：文件至少要有一个可锁的字节
                if fh.tell() == 0 and os.fstat(fh.fileno()).st_size == 0:
                    fh.write(b"\n")
                    fh.flush()
                fh.seek(0)
                deadline = time.time() + LOCK_TIMEOUT
                while True:
                    try:
                        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                        break
                    except OSError:
                        if time.time() >= deadline:
                            raise TimeoutError(f"等待反馈日志锁超时（{LOCK_TIMEOUT:.0f}s）：{lock_file}")
                        time.sleep(0.05)
            else:
                import fcntl

                fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            yield
        finally:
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
            fh.close()


def utc_now_str() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def build_feedback_record(mid: str, verdict: str, query: str = "", note: str = "",
                          when: str = "") -> dict:
    """构造一条反馈记录（可选字段为空就省略，不保存记忆正文）。"""
    v = str(verdict or "").strip().lower()
    if v not in VALID_VERDICTS:
        raise ValueError(f"verdict 只能是 {', '.join(VALID_VERDICTS)}，收到 {verdict!r}")
    mid = str(mid or "").strip()
    if not mid:
        raise ValueError("id 不能为空")
    rec = {"v": FEEDBACK_VERSION, "ts": when or utc_now_str(), "id": mid, "verdict": v}
    if query:
        rec["query"] = str(query)
    if note:
        rec["note"] = str(note)
    return rec


def append_feedback(root, records: list[dict]) -> int:
    """把一批记录（先全部序列化）加锁后追加进 feedback.jsonl；返回写入条数。

    只在末尾追加：不重写、不清除已有的坏行。末尾缺换行时先补换行再写。
    """
    if not records:
        return 0
    payload = "\n".join(json.dumps(r, ensure_ascii=False) for r in records) + "\n"
    p = feedback_path(root)
    with _file_lock(Path(root)):
        need_nl = False
        if p.exists() and p.stat().st_size > 0:
            with p.open("rb") as f:
                f.seek(-1, os.SEEK_END)
                need_nl = f.read(1) != b"\n"
        with p.open("ab") as f:
            if need_nl:
                f.write(b"\n")
            f.write(payload.encode("utf-8"))
            f.flush()
            os.fsync(f.fileno())
    return len(records)


def _parse_ts(ts: str) -> datetime:
    return datetime.fromisoformat(str(ts).replace("Z", "+00:00")).astimezone(timezone.utc)


def _is_valid_record(obj) -> bool:
    if not isinstance(obj, dict):
        return False
    if obj.get("v") != FEEDBACK_VERSION:
        return False
    if not isinstance(obj.get("id"), str) or not obj["id"].strip():
        return False
    if obj.get("verdict") not in VALID_VERDICTS:
        return False
    ts = obj.get("ts")
    if not isinstance(ts, str):
        return False
    try:
        _parse_ts(ts)
    except (ValueError, TypeError):
        return False
    return True


def iter_feedback(root):
    """流式产出 feedback.jsonl 里所有**有效**记录；坏行 / 坏编码 / 非对象一律跳过。

    日志不存在时不创建任何文件。读取也走同一把锁，避免读到写一半的行。
    """
    p = feedback_path(root)
    if not p.exists():
        return
    with _file_lock(Path(root)):
        raw_lines = p.read_bytes().splitlines()
    for raw in raw_lines:
        if not raw.strip():
            continue
        try:
            obj = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            continue
        if _is_valid_record(obj):
            yield obj


def feedback_stats(root) -> dict:
    """取用反馈摘要：各 verdict 计数 + 最近一次反馈时间（按时间对象取最大）。"""
    stats = {"total": 0, "used": 0, "modified": 0, "unused": 0, "last_feedback_at": None}
    last_dt: datetime | None = None
    for rec in iter_feedback(root):
        stats[rec["verdict"]] += 1
        stats["total"] += 1
        dt = _parse_ts(rec["ts"])
        if last_dt is None or dt > last_dt:
            last_dt = dt
            stats["last_feedback_at"] = rec["ts"]
    return stats
