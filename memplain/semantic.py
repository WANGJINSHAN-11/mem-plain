#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""memplain.semantic —— 可选语义检索层（向量）。

词法检索（index.py）仍是主干；这一层是加分项：给每条记忆算一个 512 维向量，
查询时按余弦相似度把「语义相近但字面不命中」的条目也捞进候选
（比如查「系统崩溃」能摸到写着「蓝屏 0xA」的那条）。

设计：
- 依赖全部可选：numpy + onnxruntime + tokenizers。缺了它，memplain 一切照旧（纯词法）。
- 模型：BAAI/bge-small-zh-v1.5 的 ONNX 量化版（~24MB，CPU 上几毫秒/条）。
  默认放在 ~/.memplain/models/bge-small-zh-v1.5/（或 MEMPlAIN_MODEL_DIR）。
  用 `memplain-embed download` 从 hf-mirror 下载（国内直连可达）。
- 向量是派生缓存：<记忆目录>/.index/vectors.db（SQLite）；删掉会自动重建。
- 增量：只给新条目算向量（按 entry_id 去重）；模型名变了整表重建。
- 兜底检索（index.py 里用，2026-12-22 压测后改成两段式）：
  * 关键词有命中 → 不用语义（排序与纯词法 0.9.1 完全一致）
  * 关键词一条都没命中 → 才用语义兜底：余弦 >= SIM_MIN 的条目入选，分数 = cosine * SIM_SCALE
  * 没有模型 / 模型加载失败 → sim_map 为空，行为与纯词法完全一致
  * 为什么不再给关键词命中的条目加分：0.10.1 的 0.10.0 压测（144 题 / 30 万条）
    里同模板的高相似噪声会把真答案顶下去（first 56→30、ok 136→51）。
- 性能：线程数读环境变量 MEMPlAIN_EMB_THREADS（默认 min(8, CPU 核数)）；
  向量矩阵按索引来源快照缓存在进程内，记忆没变时查询不重读 600MB。
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import threading
import urllib.request
from pathlib import Path
from typing import Iterable

MODEL_NAME = "bge-small-zh-v1.5"
MODEL_ID = "bge-small-zh-v1.5-q"          # 量化版标识（写进 vectors.db 的 model 列）
MODEL_REPO = "Xenova/bge-small-zh-v1.5"    # 带 ONNX 的镜像仓库
MODEL_FILES = {
    "tokenizer.json": "tokenizer.json",
    "config.json": "config.json",
    "model.onnx": "onnx/model_quantized.onnx",
}
HF_MIRROR = "https://hf-mirror.com"
MODEL_DIR_ENV = "MEMPlAIN_MODEL_DIR"

# 混合打分参数（校准自 2026-12-22 的相似度实测：相关 0.46–0.64，无关 0.20–0.30）
SIM_MIN = 0.42      # 关键词未命中时，语义入选的最低余弦
SIM_SCALE = 10.0    # 语义候选的分数换算（0.42→4.2，0.6→6.0，介于词法部分命中与全命中之间）
SIM_BOOST_BASE = 0.30   # 关键词命中时，超过这个余弦才开始加分
SIM_BOOST = 5.0         # 每 1.0 余弦的加分（0.6→+1.5，0.8→+2.5）

_EMB_CACHE: dict[str, "Embedder | None"] = {}
_EMB_LOCK = threading.Lock()
_VEC_LOCK = threading.RLock()


def model_dir() -> Path:
    env = os.environ.get(MODEL_DIR_ENV, "").strip()
    if env:
        return Path(env)
    return Path.home() / ".memplain" / "models" / MODEL_NAME


# ── 嵌入器 ────────────────────────────────────────────────

class Embedder:
    """bge-small-zh-v1.5 ONNX 推理。输出 L2 归一化后的 CLS 向量（512 维）。"""

    def __init__(self, directory: Path):
        import numpy as np
        import onnxruntime as ort
        from tokenizers import Tokenizer

        self._np = np
        self._dir = Path(directory)
        self.tok = Tokenizer.from_file(str(self._dir / "tokenizer.json"))
        self.tok.enable_truncation(max_length=512)
        pad = self.tok.token_to_id("[PAD]")
        self.tok.enable_padding(pad_id=0 if pad is None else int(pad), pad_token="[PAD]")

        opts = ort.SessionOptions()
        try:
            n_threads = int(os.environ.get("MEMPlAIN_EMB_THREADS", "0") or 0)
        except ValueError:
            n_threads = 0
        opts.intra_op_num_threads = n_threads if n_threads > 0 else min(8, os.cpu_count() or 2)
        self.sess = ort.InferenceSession(
            str(self._dir / "model.onnx"), opts, providers=["CPUExecutionProvider"])
        self.input_names = {i.name for i in self.sess.get_inputs()}
        shape = self.sess.get_outputs()[0].shape
        self.dim = int(shape[-1]) if isinstance(shape[-1], int) else 512
        self.model_id = MODEL_ID

    def embed(self, texts: Iterable[str]) -> "object":
        texts = list(texts)
        np = self._np
        if not texts:
            return np.zeros((0, self.dim), dtype=np.float32)
        enc = self.tok.encode_batch(texts)
        ids = np.array([e.ids for e in enc], dtype=np.int64)
        mask = np.array([e.attention_mask for e in enc], dtype=np.int64)
        feeds = {"input_ids": ids, "attention_mask": mask}
        if "token_type_ids" in self.input_names:
            feeds["token_type_ids"] = np.zeros_like(ids)
        out = self.sess.run(None, feeds)[0]
        cls = out[:, 0, :]                       # bge：CLS 池化
        norm = np.linalg.norm(cls, axis=1, keepdims=True)
        norm[norm == 0] = 1.0
        return (cls / norm).astype(np.float32)


def get_embedder() -> "Embedder | None":
    """加载成功返回 Embedder；没装依赖 / 没下载模型 / 加载失败返回 None（静默退回词法）。"""
    d = model_dir()
    key = str(d)
    with _EMB_LOCK:
        if key in _EMB_CACHE:
            return _EMB_CACHE[key]
    emb: "Embedder | None" = None
    try:
        if (d / "model.onnx").exists() and (d / "tokenizer.json").exists():
            emb = Embedder(d)
    except Exception:
        emb = None
    with _EMB_LOCK:
        _EMB_CACHE[key] = emb
    return emb


# ── 向量库 ────────────────────────────────────────────────

def _db_path(root: Path) -> Path:
    return Path(root) / ".index" / "vectors.db"


def _connect(root: Path) -> sqlite3.Connection:
    p = _db_path(root)
    p.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(str(p), timeout=15.0, check_same_thread=False)
    db.execute("PRAGMA busy_timeout=15000")
    try:
        db.execute("PRAGMA journal_mode=WAL")
    except sqlite3.DatabaseError:
        pass
    db.execute(
        "CREATE TABLE IF NOT EXISTS vectors ("
        "entry_id TEXT PRIMARY KEY, model TEXT NOT NULL, dim INTEGER NOT NULL, vec BLOB NOT NULL)")
    db.commit()
    return db


def _corpus(store) -> dict[str, str]:
    """当前所有可检索条目的「ID → 用于嵌入的文本」。"""
    from . import indexdb

    idx = indexdb.get_index(store)
    idx.refresh()
    items: dict[str, str] = {}
    for e in idx.all_events(include_archive=True):
        items[e["id"]] = (e["text"] + " " + " ".join(e["tags"])).strip()
    for row in idx.all_lines("archive"):
        items[row["id"]] = row["text"]
    for row in idx.all_lines("note"):
        items[row["id"]] = row["text"]
    for sec in idx.all_sections():
        items[sec["id"]] = (sec["title"] + "\n" + sec["body"]).strip()
    return items


def _embed_texts(embedder: Embedder, texts: list[str], batch: int = 16) -> "object":
    import numpy as np
    mats = []
    for i in range(0, len(texts), batch):
        mats.append(embedder.embed(texts[i:i + batch]))
    return np.vstack(mats) if mats else np.zeros((0, embedder.dim), dtype=np.float32)


_VEC_CACHE: dict[str, tuple] = {}   # root -> (sources_snapshot, ids, matrix)


def ensure_vectors(store, embedder: Embedder) -> "tuple[list[str], object]":
    """增量补齐向量，返回 (ids, matrix)（只返回 model==当前模型 的行）。

    进程内按索引来源快照缓存矩阵：记忆文件没变时直接返回，不重读 600MB 向量表
    （30 万条时每查询一次 8.4s 的根源）。
    """
    import numpy as np
    from . import indexdb

    with _VEC_LOCK:
        idx = indexdb.get_index(store)
        idx.refresh()
        fp = idx._sources_snapshot
        key = str(store.root)
        cached = _VEC_CACHE.get(key)
        if cached is not None and cached[0] == fp:
            return cached[1], cached[2]
        items = _corpus(store)
        db = _connect(store.root)
        try:
            try:
                rows = db.execute("SELECT entry_id, model FROM vectors").fetchall()
            except sqlite3.DatabaseError:
                db.execute("DROP TABLE IF EXISTS vectors")
                db.execute(
                    "CREATE TABLE vectors ("
                    "entry_id TEXT PRIMARY KEY, model TEXT NOT NULL, dim INTEGER NOT NULL, vec BLOB NOT NULL)")
                db.commit()
                rows = []
            # 模型换了 → 整表清掉重来
            other = [r[0] for r in rows if r[1] != MODEL_ID]
            if other:
                db.executemany("DELETE FROM vectors WHERE entry_id = ?", [(x,) for x in other])
            have = {r[0] for r in rows if r[1] == MODEL_ID}
            stale = have - set(items)
            if stale:
                db.executemany("DELETE FROM vectors WHERE entry_id = ?", [(x,) for x in stale])
                have -= stale
            missing = [k for k in items if k not in have]
            if missing:
                vecs = _embed_texts(embedder, [items[k] for k in missing])
                payload = []
                for k, v in zip(missing, vecs):
                    payload.append((k, MODEL_ID, embedder.dim, v.astype(np.float32).tobytes()))
                db.executemany(
                    "INSERT OR REPLACE INTO vectors(entry_id, model, dim, vec) VALUES (?,?,?,?)",
                    payload)
            db.commit()
            rows2 = db.execute(
                "SELECT entry_id, vec FROM vectors WHERE model = ?", (MODEL_ID,)).fetchall()
        finally:
            db.close()

    ids = [r[0] for r in rows2]
    if not rows2:
        mat = np.zeros((0, embedder.dim), dtype=np.float32)
    else:
        mat = np.frombuffer(b"".join(r[1] for r in rows2), dtype=np.float32).reshape(
            len(rows2), embedder.dim).copy()
    with _VEC_LOCK:
        _VEC_CACHE[key] = (fp, ids, mat)
    return ids, mat


def similarities(store, embedder: Embedder, query: str) -> dict[str, float]:
    """返回 {entry_id: cosine}（按当前查询）。"""
    import numpy as np

    ids, mat = ensure_vectors(store, embedder)
    if not ids:
        return {}
    qv = embedder.embed([query])[0]
    sims = mat @ qv
    return {i: float(s) for i, s in zip(ids, sims)}


def embed_similarities(embedder: Embedder, query: str, texts: list[str]) -> list[float]:
    """给少量候选文本打语义分（query 与每条 texts 的余弦）。

    候选内重排用：不碰全量向量表，每查只 embed 十几条候选。
    """
    if not texts:
        return []
    import numpy as np

    qv = embedder.embed([query])[0]
    v = embedder.embed(texts)
    return [float(x) for x in (v @ qv)]


def vector_count(store) -> int:
    try:
        p = _db_path(store.root)
        if not p.exists():
            return 0
        db = sqlite3.connect(str(p), timeout=5.0)
        try:
            n = db.execute("SELECT COUNT(*) FROM vectors WHERE model = ?", (MODEL_ID,)).fetchone()[0]
        finally:
            db.close()
        return int(n)
    except Exception:
        return 0


def status(store=None) -> dict:
    emb = get_embedder()
    d = model_dir()
    out = {
        "available": emb is not None,
        "model": MODEL_NAME,
        "model_id": MODEL_ID,
        "dir": str(d),
        "files": {k: (d / k).exists() for k in ("tokenizer.json", "config.json", "model.onnx")},
    }
    if store is not None:
        out["vectors"] = vector_count(store)
    return out


# ── 下载 / 构建 CLI ────────────────────────────────────────

def download_model(dest: Path | None = None, mirror: str = HF_MIRROR) -> list[str]:
    d = Path(dest) if dest else model_dir()
    d.mkdir(parents=True, exist_ok=True)
    done: list[str] = []
    base = mirror.rstrip("/") + "/" + MODEL_REPO + "/resolve/main/"
    for name, remote in MODEL_FILES.items():
        out = d / name
        if out.exists() and out.stat().st_size > 0:
            done.append(f"{name}（已存在）")
            continue
        req = urllib.request.Request(base + remote, headers={"User-Agent": "memplain-embed"})
        with urllib.request.urlopen(req, timeout=120) as r, open(out, "wb") as f:
            while True:
                chunk = r.read(1 << 16)
                if not chunk:
                    break
                f.write(chunk)
        done.append(f"{name}（{out.stat().st_size} B）")
    return done


def main(argv: list[str] | None = None) -> int:
    import argparse

    p = argparse.ArgumentParser(prog="memplain-embed",
                                description="memplain 语义检索：模型下载 / 向量库构建 / 状态")
    p.add_argument("action", nargs="?", choices=["status", "download", "build", "search"],
                   default="status")
    p.add_argument("query", nargs="?", default="")
    p.add_argument("--memory-dir", default=None, help="记忆目录（默认 $MEMORY_DIR 或 ~/memory）")
    p.add_argument("--mirror", default=HF_MIRROR)
    a = p.parse_args(argv)

    if a.memory_dir:
        os.environ["MEMORY_DIR"] = a.memory_dir
    from .store import MemoryStore

    if a.action == "download":
        for line in download_model(mirror=a.mirror):
            print(line)
        return 0
    if a.action == "status":
        store = MemoryStore()
        print(json.dumps(status(store), ensure_ascii=False, indent=2))
        return 0
    if a.action == "build":
        store = MemoryStore()
        emb = get_embedder()
        if emb is None:
            print("模型不可用：先跑 `memplain-embed download`，并确认已装 numpy/onnxruntime/tokenizers")
            return 2
        ids, _ = ensure_vectors(store, emb)
        print(f"向量库就绪：{len(ids)} 条（{_db_path(store.root)}）")
        return 0
    if a.action == "search":
        from . import index
        store = MemoryStore()
        res = index.search(store, query=a.query, semantic=True)
        print(index.render_search(res))
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
