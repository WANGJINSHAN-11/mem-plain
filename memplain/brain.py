#!/usr/bin/env python3
"""记忆脑图生成器：把记忆渲染成一张"神经元网络"（离线、自包含 HTML）。

用法：python memory_brain.py [--out 路径]
"""

import json
import math
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

MEM = Path(os.environ.get("MEMORY_DIR") or (Path.home() / "memory"))
OUT = MEM / "记忆脑图.html"


def now_local():
    return datetime.now(timezone.utc).astimezone()


def parse_iso(ts):
    try:
        return datetime.fromisoformat(str(ts).replace("Z", "+00:00")).astimezone()
    except Exception:
        return None


def parse_sections(path: Path):
    if not path.exists():
        return []
    text = path.read_text(encoding="utf-8", errors="replace")
    secs, cur = [], None
    for line in text.splitlines():
        if line.startswith("## "):
            cur = {"title": line[3:].strip(), "lines": []}
            secs.append(cur)
        elif cur is not None:
            cur["lines"].append(line)
    out = []
    for s in secs:
        body = "\n".join(s["lines"]).strip()
        out.append({
            "title": s["title"],
            "bytes": len(body.encode("utf-8")),
            "lines": len(s["lines"]),
            "preview": body[:1200],
        })
    return out


def file_info(p: Path):
    if not p.exists():
        return None
    st = p.stat()
    with p.open("rb") as f:
        lines = sum(1 for _ in f)
    return {
        "name": p.name,
        "bytes": st.st_size,
        "lines": lines,
        "mtime": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M"),
        "days": (now_local() - datetime.fromtimestamp(st.st_mtime).astimezone()).days,
    }


def build_data():
    names = ["FACT.md", "FACT.archive.md", "JOURNAL.jsonl", "USER.md", "SOUL.md"]
    files = [x for x in (file_info(MEM / n) for n in names) if x]

    journal_path = MEM / "JOURNAL.jsonl"
    entries = []
    if journal_path.exists():
        for line in journal_path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                e = json.loads(line)
            except Exception:
                continue
            if isinstance(e, dict):
                entries.append(e)

    tag_count = {}
    for e in entries:
        for t in (e.get("tags") or []):
            t = str(t)
            tag_count[t] = tag_count.get(t, 0) + 1
    tags_top = [{"name": k, "count": v} for k, v in sorted(tag_count.items(), key=lambda kv: -kv[1])[:18]]
    top_names = {t["name"]: i for i, t in enumerate(tags_top)}

    co = {}
    for e in entries:
        idx = sorted({top_names[str(t)] for t in (e.get("tags") or []) if str(t) in top_names})
        for a in range(len(idx)):
            for b in range(a + 1, len(idx)):
                key = (idx[a], idx[b])
                co[key] = co.get(key, 0) + 1
    tag_links = [[a, b, c] for (a, b), c in sorted(co.items(), key=lambda kv: -kv[1])[:60] if c >= 2]

    today = now_local().date()
    today_count = 0
    first_ts = last_ts = None
    for e in entries:
        dt = parse_iso(e.get("ts"))
        if dt is None:
            continue
        if first_ts is None or dt < first_ts:
            first_ts = dt
        if last_ts is None or dt > last_ts:
            last_ts = dt
        if dt.date() == today:
            today_count += 1

    recent = []
    for e in entries[-8:][::-1]:
        dt = parse_iso(e.get("ts"))
        recent.append({
            "when": dt.strftime("%m-%d %H:%M") if dt else "?",
            "tags": [str(t) for t in (e.get("tags") or [])][:4],
            "text": str(e.get("text", ""))[:200],
        })

    def kb(n):
        return round(n / 1024, 1)

    fact = parse_sections(MEM / "FACT.md")
    archive = parse_sections(MEM / "FACT.archive.md")
    for s in fact + archive:
        s["kb"] = kb(s["bytes"])

    D = {
        "generated": now_local().strftime("%Y-%m-%d %H:%M"),
        "files": files,
        "fact": fact,
        "archive": archive,
        "tags": tags_top,
        "tagLinks": tag_links,
        "recent": recent,
        "journal": {
            "count": len(entries),
            "today": today_count,
            "first": first_ts.strftime("%Y-%m-%d") if first_ts else "?",
            "last": last_ts.strftime("%Y-%m-%d %H:%M") if last_ts else "?",
        },
    }
    apply_curve_heat(D)
    return D


def apply_curve_heat(D):
    """按 curve.json 的 S 值给每个 JOURNAL 标签算亮度（0~1）。
    亮度 = 该 tag 所有事件 S 之和 / 全库最大和。没有 curve.json 就不加。"""
    cp = MEM / "curve.json"
    if not cp.exists():
        return
    try:
        cur = json.loads(cp.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return
    sums = {}
    for rec in (cur.get("events") or {}).values():
        for t in (rec.get("tags") or []):
            sums[str(t)] = sums.get(str(t), 0.0) + float(rec.get("S") or 0)
    mx = max(sums.values()) if sums else 0.0
    for t in D["tags"]:
        v = sums.get(t["name"], 0.0)
        t["heat"] = round((v / mx) if mx else 0.0, 3)


TEMPLATE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>记忆脑图</title>
<style>
  * { box-sizing: border-box; }
  html, body { height: 100%; margin: 0; background: #04060c; color: #c9d8ee;
    font-family: "Microsoft YaHei", "PingFang SC", system-ui, sans-serif; overflow: hidden; }
  #app { display: grid; grid-template-columns: 268px 1fr 292px; grid-template-rows: 46px 1fr; height: 100%; }

  header { grid-column: 1 / -1; display: flex; align-items: center; gap: 12px; padding: 0 16px;
    border-bottom: 1px solid rgba(96,140,200,.16); background: rgba(6,12,22,.85); }
  .brand { font-size: 15px; font-weight: 700; letter-spacing: .5px;
    background: linear-gradient(90deg, #8bffb6, #56c8ff 55%, #b28dff);
    -webkit-background-clip: text; background-clip: text; color: transparent; }
  .chip { font-size: 11px; padding: 3px 9px; border-radius: 20px; color: #8fb2d8;
    border: 1px solid rgba(110,160,220,.28); background: rgba(30,55,90,.24); white-space: nowrap; }
  .chip b { color: #d9ecff; font-weight: 600; }
  .chip.up { color: #7ff0b0; border-color: rgba(90,220,150,.35); background: rgba(30,90,60,.2); }
  .grow { flex: 1; }
  .btn { font-size: 11.5px; color: #a8c6e8; padding: 5px 11px; border-radius: 8px; cursor: pointer;
    border: 1px solid rgba(110,160,220,.28); background: rgba(20,38,64,.5); user-select: none; }
  .btn:hover { color: #fff; border-color: rgba(140,200,255,.55); background: rgba(30,60,100,.6); }
  .hint { font-size: 11px; color: #58749a; }

  aside { overflow-y: auto; padding: 14px 12px 24px; border-right: 1px solid rgba(96,140,200,.12); }
  aside.right { border-right: none; border-left: 1px solid rgba(96,140,200,.12); }
  aside::-webkit-scrollbar { width: 8px; }
  aside::-webkit-scrollbar-thumb { background: rgba(90,140,200,.25); border-radius: 8px; }

  .h { font-size: 11px; letter-spacing: 1px; color: #5f7ea6; margin: 14px 0 8px; }
  .h:first-child { margin-top: 0; }

  .card { border-radius: 10px; padding: 8px 10px; margin-bottom: 7px;
    background: linear-gradient(180deg, rgba(20,36,60,.75), rgba(14,26,46,.6));
    border: 1px solid rgba(96,140,200,.14); cursor: default; }
  .card .n { font-size: 12px; color: #d5e6fb; display: flex; justify-content: space-between; }
  .card .n span:last-child { color: #7fa6cf; font-variant-numeric: tabular-nums; }
  .card .m { font-size: 10.5px; color: #5f7ea6; margin-top: 2px; }
  .bar { height: 3px; border-radius: 3px; background: rgba(90,140,200,.16); margin-top: 6px; overflow: hidden; }
  .bar i { display: block; height: 100%; border-radius: 3px;
    background: linear-gradient(90deg, #3f8cff, #7ee787); }

  .row { display: flex; align-items: center; gap: 7px; font-size: 11.5px; color: #a9c4e2;
    padding: 3px 0; cursor: pointer; }
  .row:hover { color: #fff; }
  .row .t { flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .row .c { color: #6f92b8; font-variant-numeric: tabular-nums; }
  .dot { width: 7px; height: 7px; border-radius: 50%; flex: none; }

  .entry { font-size: 11px; color: #86a4c6; line-height: 1.5; padding: 6px 0;
    border-bottom: 1px dashed rgba(96,140,200,.12); }
  .entry b { color: #cfe2f7; font-weight: 500; }

  #stage { position: relative; overflow: hidden; }
  canvas { display: block; width: 100%; height: 100%; cursor: grab; }
  canvas.drag { cursor: grabbing; }
  #tip { position: absolute; pointer-events: none; opacity: 0; transition: opacity .12s;
    font-size: 11px; color: #dcecff; background: rgba(8,18,32,.92); padding: 5px 9px;
    border: 1px solid rgba(110,170,230,.35); border-radius: 7px; white-space: nowrap;
    box-shadow: 0 6px 22px rgba(0,0,0,.55); transform: translate(-50%, -160%); }
  #legend { position: absolute; left: 18px; bottom: 14px; display: flex; gap: 15px; flex-wrap: wrap;
    font-size: 11px; color: #6f8cb3; pointer-events: none; }
  #legend i { display: inline-block; width: 8px; height: 8px; border-radius: 50%; margin-right: 5px;
    vertical-align: middle; box-shadow: 0 0 9px currentColor; }

  #detail { position: absolute; right: 14px; top: 14px; width: 330px; max-height: calc(100% - 28px);
    overflow-y: auto; opacity: 0; pointer-events: none; transition: opacity .16s, transform .16s;
    transform: translateX(8px); border-radius: 12px; padding: 13px 14px;
    background: rgba(8,16,28,.94); border: 1px solid rgba(110,170,230,.3);
    box-shadow: 0 14px 40px rgba(0,0,0,.6); }
  #detail.on { opacity: 1; pointer-events: auto; transform: none; }
  #detail h3 { margin: 0 24px 6px 0; font-size: 13px; color: #d9ecff; }
  #detail .meta { font-size: 11px; color: #6f92b8; margin-bottom: 8px; }
  #detail pre { margin: 0; font-size: 11px; line-height: 1.55; color: #9db9d8; white-space: pre-wrap;
    word-break: break-word; font-family: inherit; }
  #detail .x { position: absolute; right: 12px; top: 10px; color: #5b7599; cursor: pointer; font-size: 14px; }
</style>
</head>
<body>
<div id="app">
  <header>
    <div class="brand">✦ 记忆脑图</div>
    <div class="chip"><b id="c1">–</b> 个神经元</div>
    <div class="chip"><b id="c2">–</b> 条突触</div>
    <div class="chip up" id="c3">今天 +0</div>
    <div class="chip" id="c4">–</div>
    <div class="grow"></div>
    <div class="btn" id="replay">重播电位</div>
    <div class="btn" id="toggleLabels">显示标签</div>
    <div class="btn" id="theme">暖色</div>
    <a class="btn" href="记忆地图.html" style="text-decoration:none">切到星图 →</a>
    <div class="hint">拖动平移 · 滚轮缩放 · 悬停看名字 · 点击看内容 · Esc 关闭</div>
  </header>

  <aside class="left">
    <div class="h">记忆文件</div>
    <div id="files"></div>
    <div class="h">FACT 节（按体积）</div>
    <div id="factList"></div>
  </aside>

  <div id="stage">
    <canvas id="cv"></canvas>
    <div id="tip"></div>
    <div id="legend">
      <span><i data-tone="core"></i>FACT 核心</span>
      <span><i data-tone="fact"></i>FACT 胞体</span>
      <span><i data-tone="fact2"></i>大节</span>
      <span><i data-tone="archive"></i>归档原段</span>
      <span><i data-tone="tag"></i>JOURNAL 标签</span>
    </div>
    <div id="detail"><span class="x" id="dx">✕</span><h3></h3><div class="meta"></div><pre></pre></div>
  </div>

  <aside class="right">
    <div class="h">JOURNAL 标签（共现连线）</div>
    <div id="tagList"></div>
    <div class="h">最近 8 条</div>
    <div id="recent"></div>
  </aside>
</div>

<script>
const D = __DATA__;
(() => {
  const cv = document.getElementById('cv');
  const g = cv.getContext('2d');
  const tip = document.getElementById('tip');
  const detail = document.getElementById('detail');
  const dTitle = detail.querySelector('h3');
  const dMeta = detail.querySelector('.meta');
  const dPre = detail.querySelector('pre');

  let W = 0, H = 0, DPR = 1, fit = 1;
  const view = { zoom: 1, x: 0, y: 0 };
  window.__view = view;  // 供自动刷新脚本保存/恢复视角

  const THEMES = {
    cool: { core: '#7ee787', fact: '#5aa9ff', fact2: '#a371f7', archive: '#8b949e', tag: '#39c5cf',
      blob: [[0.28, 0.32, '110,160,255', 0.10], [0.72, 0.68, '120,220,190', 0.075], [0.52, 0.2, '150,120,255', 0.06]] },
    warm: { core: '#ffd166', fact: '#ff9f57', fact2: '#ff6f9c', archive: '#c2a189', tag: '#ffc75f',
      blob: [[0.28, 0.32, '255,150,90', 0.10], [0.72, 0.68, '255,110,160', 0.07], [0.52, 0.2, '255,210,120', 0.06]] },
  };
  let themeName = 'cool';
  let COL = THEMES[themeName];
  const nodes = [], edges = [], pulses = [], waves = [];
  let hovered = null, selected = null, showTagLabels = false;
  let focus = new Set();

  const core = { kind: 'core', label: 'FACT', meta: '长期记忆核心', size: 54, tone: 'core',
    color: COL.core, x: 0, y: 0, vx: 0, vy: 0, flash: 0, ph: Math.random() * 6.28 };
  nodes.push(core);

  D.fact.forEach((s, i) => {
    nodes.push({ kind: 'fact', label: s.title, meta: s.kb + ' KB · ' + s.lines + ' 行', preview: s.preview,
      color: COL[i < 10 ? 'fact' : 'fact2'], size: 6 + Math.sqrt(s.bytes) * 0.3, tone: i < 10 ? 'fact' : 'fact2',
      x: 0, y: 0, vx: 0, vy: 0, flash: 0, ph: Math.random() * 6.28, idx: i });
  });
  D.archive.forEach(s => {
    nodes.push({ kind: 'archive', label: s.title, meta: s.kb + ' KB · 归档', preview: s.preview,
      color: COL.archive, size: 4.5 + Math.sqrt(s.bytes) * 0.2, tone: 'archive',
      x: 0, y: 0, vx: 0, vy: 0, flash: 0, ph: Math.random() * 6.28 });
  });
  const tagStart = nodes.length;
  D.tags.forEach(t => {
    nodes.push({ kind: 'tag', label: '#' + t.name,
      meta: t.count + ' 条事件 · 曲线强度 ' + (t.heat === undefined ? 0.5 : t.heat),
      color: COL.tag, size: 4.5 + Math.sqrt(t.count) * 0.85, tone: 'tag',
      heat: (t.heat === undefined ? 0.5 : t.heat),
      x: 0, y: 0, vx: 0, vy: 0, flash: 0, ph: Math.random() * 6.28 });
  });

  const idxOf = new Map();
  nodes.forEach((n, i) => idxOf.set(n, i));

  nodes.forEach((n, i) => {
    if (i === 0) return;
    edges.push({ a: 0, b: i, w: n.kind === 'fact' ? 1 : n.kind === 'archive' ? 0.5 : 0.26,
      kind: n.kind === 'tag' ? 'axon' : 'dendrite', bend: (Math.random() * 2 - 1) * 26 });
  });
  D.tagLinks.forEach(([i, j, c]) => {
    edges.push({ a: tagStart + i, b: tagStart + j, w: Math.min(1, 0.3 + c * 0.16),
      kind: 'synapse', bend: (Math.random() * 2 - 1) * 14 });
  });

  /* ───── 布局：力导向，长出有机的形状 ───── */
  function seed() {
    nodes.forEach((n, i) => {
      if (i === 0) { n.x = n.y = 0; n.vx = n.vy = 0; return; }
      const a = i * 2.399963 + Math.random() * 0.4;
      const base = n.kind === 'fact' ? 190 : n.kind === 'archive' ? 300 : 340;
      const r = base + (Math.random() - 0.5) * 90;
      n.x = Math.cos(a) * r; n.y = Math.sin(a) * r * 0.9;
      n.vx = n.vy = 0;
    });
  }

  function simulate(steps) {
    const LIM = 372;
    for (let s = 0; s < steps; s++) {
      for (let i = 0; i < nodes.length; i++) {
        const A = nodes[i];
        for (let j = i + 1; j < nodes.length; j++) {
          const B = nodes[j];
          const dx = B.x - A.x, dy = B.y - A.y;
          const d2 = Math.max(dx * dx + dy * dy, 25);
          const d = Math.sqrt(d2);
          const f = (A.size + B.size) * 7.2 / d2;
          const ux = dx / d, uy = dy / d;
          A.vx -= ux * f; A.vy -= uy * f;
          B.vx += ux * f; B.vy += uy * f;
        }
      }
      for (const e of edges) {
        const A = nodes[e.a], B = nodes[e.b];
        const dx = B.x - A.x, dy = B.y - A.y;
        const d = Math.sqrt(dx * dx + dy * dy) || 1;
        const rest = e.a === 0
          ? (nodes[e.b].kind === 'tag' ? 330 : nodes[e.b].kind === 'archive' ? 272 : 188)
          : (A.size + B.size) * 2 + 26;
        const f = (d - rest) * 0.0055 * (0.5 + e.w);
        const ux = dx / d, uy = dy / d;
        A.vx += ux * f * 0.5; A.vy += uy * f * 0.5;
        B.vx -= ux * f; B.vy -= uy * f;
      }
      for (let i = 1; i < nodes.length; i++) {
        const n = nodes[i];
        const pref = n.kind === 'fact' ? 200 : n.kind === 'archive' ? 278 : 322;
        const dd = Math.hypot(n.x, n.y) || 1;
        const radial = (dd - pref) * 0.0062;
        n.vx -= n.x / dd * radial; n.vy -= n.y / dd * radial;
        n.vx -= n.x * 0.0006; n.vy -= n.y * 0.0006;
        n.vx *= 0.84; n.vy *= 0.84;
        n.x += n.vx; n.y += n.vy;
        const d = Math.hypot(n.x, n.y);
        if (d > LIM) { n.x *= LIM / d; n.y *= LIM / d; }
      }
      nodes[0].vx = nodes[0].vy = 0; nodes[0].x = nodes[0].y = 0;
    }
  }

  /* ───── 坐标 ───── */
  const cxs = () => W / 2 + view.x;
  const cys = () => H / 2 + view.y;
  const toScreen = (x, y) => ({ x: cxs() + x * view.zoom, y: cys() + y * view.zoom });
  const toWorld = (x, y) => ({ x: (x - cxs()) / view.zoom, y: (y - cys()) / view.zoom });

  function computeFit() {
    let m = 1;
    for (const n of nodes) m = Math.max(m, Math.hypot(n.x, n.y * 0.94) + n.size);
    fit = Math.min(1.0, (Math.min(W, H) * 0.455) / m);
  }

  function posOf(n, t) {
    const br = 1 + 0.02 * Math.sin(t * 0.9 + n.ph);
    return toScreen(n.x * fit, n.y * br * fit * 0.94);
  }

  /* ───── 曲线 ───── */
  function qpt(a, b, bend, t) {
    const mx = (a.x + b.x) / 2, my = (a.y + b.y) / 2;
    const dx = b.x - a.x, dy = b.y - a.y;
    const L = Math.hypot(dx, dy) || 1;
    const c1x = mx - dy / L * bend, c1y = my + dx / L * bend;
    const u = 1 - t;
    return { x: u * u * a.x + 2 * u * t * c1x + t * t * b.x,
             y: u * u * a.y + 2 * u * t * c1y + t * t * b.y };
  }

  /* ───── 背景 ───── */
  function drawBg(t) {
    g.fillStyle = '#04060c';
    g.fillRect(0, 0, W, H);
    // 星云
    const blobs = THEMES[themeName].blob;
    for (let i = 0; i < blobs.length; i++) {
      const [bx, by, rgb, a] = blobs[i];
      const x = W * bx + Math.sin(t * 0.07 + i) * 40;
      const y = H * by + Math.cos(t * 0.06 + i * 2) * 30;
      const r = Math.max(W, H) * 0.42;
      const grd = g.createRadialGradient(x, y, 0, x, y, r);
      grd.addColorStop(0, 'rgba(' + rgb + ',' + a + ')');
      grd.addColorStop(1, 'rgba(' + rgb + ',0)');
      g.fillStyle = grd;
      g.fillRect(0, 0, W, H);
    }
    // 细神经网络纹理（静态噪点感）
    g.globalAlpha = 0.5;
    for (let i = 0; i < 46; i++) {
      const x = (i * 191.7 + t * 3) % W, y = (i * 97.3 + Math.sin(i) * 40 + t * 2) % H;
      g.fillStyle = 'rgba(150,200,255,0.05)';
      g.fillRect(x, y, 1.2, 1.2);
    }
    g.globalAlpha = 1;
  }

  function drawCore(t) {
    const p = toScreen(0, 0);
    const R = nodes[0].size * view.zoom;
    const pulse = 1 + 0.05 * Math.sin(t * 1.6);
    const hx = COL.core.replace('#', '');
    const CR = parseInt(hx.slice(0, 2), 16), CG = parseInt(hx.slice(2, 4), 16), CB = parseInt(hx.slice(4, 6), 16);

    // 光晕
    let grd = g.createRadialGradient(p.x, p.y, R * 0.2, p.x, p.y, R * 3.6);
    grd.addColorStop(0, 'rgba(' + CR + ',' + CG + ',' + CB + ',0.34)');
    grd.addColorStop(0.35, 'rgba(' + CR + ',' + CG + ',' + CB + ',0.09)');
    grd.addColorStop(1, 'rgba(' + CR + ',' + CG + ',' + CB + ',0)');
    g.fillStyle = grd;
    g.beginPath(); g.arc(p.x, p.y, R * 3.6, 0, 6.2832); g.fill();

    // 胞体
    grd = g.createRadialGradient(p.x - R * 0.3, p.y - R * 0.35, R * 0.15, p.x, p.y, R * pulse);
    grd.addColorStop(0, 'rgba(255,255,255,0.96)');
    grd.addColorStop(0.35, 'rgba(' + CR + ',' + CG + ',' + CB + ',0.98)');
    grd.addColorStop(1, 'rgba(' + Math.round(CR * 0.45) + ',' + Math.round(CG * 0.5) + ',' + Math.round(CB * 0.55) + ',0.9)');
    g.fillStyle = grd;
    g.beginPath(); g.arc(p.x, p.y, R * pulse, 0, 6.2832); g.fill();

    // 核
    g.beginPath(); g.arc(p.x, p.y, R * 0.42, 0, 6.2832);
    g.fillStyle = 'rgba(6,16,20,0.72)'; g.fill();
    g.beginPath(); g.arc(p.x, p.y, R * 0.42, 0, 6.2832);
    g.strokeStyle = 'rgba(' + Math.min(255, CR + 40) + ',' + Math.min(255, CG + 40) + ',' + Math.min(255, CB + 40) + ',0.55)';
    g.lineWidth = 1.2; g.stroke();

    // 文字
    g.font = '700 ' + Math.max(11, 12 * view.zoom) + 'px "Microsoft YaHei"';
    g.textAlign = 'center'; g.textBaseline = 'middle';
    g.fillStyle = 'rgba(245,255,250,0.95)';
    g.fillText('FACT', p.x, p.y + 1);
  }

  function drawEdges(t) {
    for (const e of edges) {
      const A = nodes[e.a], B = nodes[e.b];
      const pa = posOf(A, t), pb = posOf(B, t);
      const mid = qpt(pa, pb, e.bend * view.zoom, 0.5);
      const col = e.kind === 'synapse' ? '57,197,207' : e.kind === 'axon' ? '80,190,210' : '96,150,255';
      const base = e.kind === 'synapse' ? 0.30 : e.kind === 'axon' ? 0.12 : 0.20;
      const related = selected && (focus.has(A) || focus.has(B));
      const dimE = selected && !related ? 0.18 : 1;
      const a = base * (0.55 + 0.45 * e.w) * dimE;

      // 外发光
      g.beginPath(); g.moveTo(pa.x, pa.y); g.quadraticCurveTo(mid.x, mid.y, pb.x, pb.y);
      g.strokeStyle = 'rgba(' + col + ',' + (a * 0.34) + ')';
      g.lineWidth = (2.6 + 2.4 * e.w) * view.zoom; g.stroke();

      // 纤维本体
      g.beginPath(); g.moveTo(pa.x, pa.y); g.quadraticCurveTo(mid.x, mid.y, pb.x, pb.y);
      g.strokeStyle = 'rgba(' + col + ',' + a + ')';
      g.lineWidth = (0.65 + 1.0 * e.w) * view.zoom; g.stroke();
    }
  }

  function neuron(n, t) {
    const p = posOf(n, t);
    const heat = n.kind === 'tag' ? (0.16 + 0.84 * (n.heat === undefined ? 0.5 : n.heat)) : 1;
    const r = n.size * view.zoom * (n.kind === 'tag' ? (0.52 + 0.62 * heat) : 1) * (1 + 0.05 * Math.sin(t * 1.4 + n.ph));
    const linked = selected && n !== selected && focus.has(n);
    const hit = n === hovered || linked;
    g.globalAlpha = (selected && !focus.has(n) ? 0.22 : 1) * heat;

    // 光晕
    const glow = g.createRadialGradient(p.x, p.y, r * 0.3, p.x, p.y, r * (hit ? 6.5 : 4.4));
    const c = n.color.replace('#', '');
    const R = parseInt(c.slice(0, 2), 16), G = parseInt(c.slice(2, 4), 16), B = parseInt(c.slice(4, 6), 16);
    glow.addColorStop(0, 'rgba(' + R + ',' + G + ',' + B + ',' + ((hit ? 0.5 : 0.26) * heat) + ')');
    glow.addColorStop(1, 'rgba(' + R + ',' + G + ',' + B + ',0)');
    g.fillStyle = glow;
    g.beginPath(); g.arc(p.x, p.y, r * (hit ? 6.5 : 4.4), 0, 6.2832); g.fill();

    // 激活闪
    if (n.flash > 0.02) {
      g.beginPath(); g.arc(p.x, p.y, r * (1.6 + n.flash), 0, 6.2832);
      g.strokeStyle = 'rgba(' + R + ',' + G + ',' + B + ',' + (n.flash * 0.7) + ')';
      g.lineWidth = 1.4; g.stroke();
    }

    // 胞体
    const body = g.createRadialGradient(p.x - r * 0.35, p.y - r * 0.4, r * 0.1, p.x, p.y, r);
    body.addColorStop(0, 'rgba(255,255,255,' + ((hit ? 0.95 : 0.72) * heat) + ')');
    body.addColorStop(0.45, 'rgba(' + R + ',' + G + ',' + B + ',0.95)');
    body.addColorStop(1, 'rgba(' + Math.round(R * 0.35) + ',' + Math.round(G * 0.45) + ',' + Math.round(B * 0.5) + ',0.9)');
    g.fillStyle = body;
    g.beginPath(); g.arc(p.x, p.y, r, 0, 6.2832); g.fill();

    // 内圈（像细胞核）
    g.beginPath(); g.arc(p.x, p.y, r * 0.42, 0, 6.2832);
    g.fillStyle = 'rgba(4,12,20,0.4)'; g.fill();

    // 树突小枝
    if (n.kind === 'fact') {
      g.strokeStyle = 'rgba(' + R + ',' + G + ',' + B + ',0.32)';
      g.lineWidth = Math.max(0.7, 0.9 * view.zoom);
      for (let k = 0; k < 6; k++) {
        const a = n.ph + k * 1.047 + Math.sin(t * 0.35 + k * 1.7) * 0.18;
        const x1 = p.x + Math.cos(a) * r * 1.02, y1 = p.y + Math.sin(a) * r * 1.02;
        const x2 = p.x + Math.cos(a + 0.3) * r * 2.0, y2 = p.y + Math.sin(a + 0.3) * r * 2.0;
        g.beginPath(); g.moveTo(x1, y1);
        g.quadraticCurveTo((x1 + x2) / 2 + Math.cos(a) * r * 0.25, (y1 + y2) / 2 + Math.sin(a) * r * 0.25, x2, y2);
        g.stroke();
        // 末梢小球
        g.beginPath(); g.arc(x2, y2, Math.max(0.8, r * 0.09), 0, 6.2832);
        g.fillStyle = 'rgba(' + R + ',' + G + ',' + B + ',0.35)'; g.fill();
      }
    }
    g.globalAlpha = 1;
  }

  function drawPulses(dt, t) {
    for (let i = pulses.length - 1; i >= 0; i--) {
      const p = pulses[i];
      p.t += p.sp * dt;
      const e = p.e;
      const A = nodes[e.a], B = nodes[e.b];
      const pa = posOf(A, t), pb = posOf(B, t);
      if (p.t >= 1) {
        B.flash = Math.min(1.6, B.flash + 0.9);
        pulses.splice(i, 1);
        continue;
      }
      for (let k = 0; k < 5; k++) {
        const tt = p.t - k * 0.022;
        if (tt < 0) break;
        const q = qpt(pa, pb, e.bend * view.zoom, tt);
        const a = (1 - k / 5) * 0.85;
        g.beginPath(); g.arc(q.x, q.y, Math.max(0.6, (2.2 - k * 0.35) * view.zoom), 0, 6.2832);
        g.fillStyle = p.col === 'syn' ? 'rgba(120,255,255,' + a + ')' : 'rgba(175,220,255,' + a + ')';
        g.fill();
      }
    }
    // 生成
    if (pulses.length < 78 && Math.random() < 0.34) {
      const e = edges[(Math.random() * edges.length) | 0];
      pulses.push({ e, t: 0, sp: 0.5 + Math.random() * 0.7, col: e.kind === 'synapse' ? 'syn' : 'den' });
    }
    for (const n of nodes) n.flash *= 0.93;
  }

  function drawWaves(dt) {
    for (let i = waves.length - 1; i >= 0; i--) {
      const w = waves[i];
      w.r += dt * 190; w.life -= dt * 0.55;
      if (w.life <= 0) { waves.splice(i, 1); continue; }
      g.beginPath(); g.arc(w.x, w.y, w.r, 0, 6.2832);
      g.strokeStyle = 'rgba(126,231,200,' + (w.life * 0.22) + ')';
      g.lineWidth = 1.2; g.stroke();
    }
  }

  function drawLabels(dt) {
    const list = [];
    for (const n of nodes) {
      if (n.kind === 'core') continue;
      const hit = n === hovered;
      if (n.kind === 'fact' || hit || (showTagLabels && n.kind === 'tag')) {
        const p = posOf(n, t0);
        const r = n.size * view.zoom;
        const fs = Math.min(12, Math.max(9, (n.kind === 'tag' ? 9.5 : 10.5) * (0.85 + view.zoom * 0.25)));
        list.push({
          x: p.x, y: p.y + r + fs + 4, fs,
          text: n.label.length > 11 ? n.label.slice(0, 11) + '…' : n.label,
          hit, alpha: n.kind === 'tag' ? 0.75 : 0.86,
        });
      }
    }
    list.sort((a, b) => b.fs - a.fs);
    const boxes = [];
    for (const l of list) {
      g.font = '600 ' + l.fs + 'px "Microsoft YaHei"';
      const w = g.measureText(l.text).width, h = l.fs + 4;
      const x0 = l.x - w / 2 - 3, y0 = l.y - h / 2;
      if (boxes.some(b => x0 < b.x + b.w && x0 + w + 6 > b.x && y0 < b.y + h && y0 + h > b.y)) continue;
      boxes.push({ x: x0, y: y0, w: w + 6, h });
      g.textAlign = 'center'; g.textBaseline = 'middle';
      g.fillStyle = l.hit ? '#ffffff' : 'rgba(198,222,250,' + l.alpha + ')';
      g.shadowColor = 'rgba(0,0,0,.95)'; g.shadowBlur = 6;
      g.fillText(l.text, Math.max(26, Math.min(W - 26, l.x)), l.y + 1);
      g.shadowBlur = 0;
    }
  }

  let t0 = 0, last = 0;

  function frame(now) {
    const dt = Math.min(0.05, (now - last) / 1000 || 0.016);
    last = now; t0 += dt;
    const t = t0;

    drawBg(t);
    drawEdges(t);
    drawWaves(dt);

    // 波：偶尔从某个神经元扩散
    if (Math.random() < 0.008) {
      const n = nodes[(1 + Math.random() * (nodes.length - 1)) | 0];
      const p = toScreen(n.x, n.y);
      waves.push({ x: p.x, y: p.y, r: n.size * view.zoom, life: 1 });
    }

    drawCore(t);
    for (const n of nodes) if (n.kind !== 'core') neuron(n, t);
    drawPulses(dt, t);
    drawLabels(dt);

    if (hovered) {
      const p = posOf(hovered, t0);
      tip.style.opacity = 1;
      tip.style.left = p.x + 'px';
      tip.style.top = (p.y - hovered.size * view.zoom - 4) + 'px';
      tip.textContent = hovered.label + ' · ' + hovered.meta;
    } else {
      tip.style.opacity = 0;
    }

    requestAnimationFrame(frame);
  }

  /* ───── 交互 ───── */
  let drag = null;
  function localPos(e) {
    const r = cv.getBoundingClientRect();
    return { x: e.clientX - r.left, y: e.clientY - r.top };
  }
  function hitTest(mx, my) {
    let best = null, bd = 1e9;
    for (const n of nodes) {
      const p = posOf(n, t0);
      const r = Math.max(n.size * view.zoom + 9, 15);
      const d = (mx - p.x) ** 2 + (my - p.y) ** 2;
      if (d <= r * r && d < bd) { bd = d; best = n; }
    }
    return best;
  }
  cv.addEventListener('mousemove', e => {
    const m = localPos(e);
    if (drag) {
      view.x = drag.vx + (e.clientX - drag.ex);
      view.y = drag.vy + (e.clientY - drag.ey);
      return;
    }
    hovered = hitTest(m.x, m.y);
  });
  cv.addEventListener('mousedown', e => {
    drag = { ex: e.clientX, ey: e.clientY, vx: view.x, vy: view.y };
    cv.classList.add('drag');
  });
  window.addEventListener('mouseup', () => { drag = null; cv.classList.remove('drag'); });
  cv.addEventListener('wheel', e => {
    e.preventDefault();
    const m = localPos(e);
    const before = toWorld(m.x, m.y);
    view.zoom = Math.max(0.45, Math.min(2.6, view.zoom * (e.deltaY < 0 ? 1.08 : 0.925)));
    const after = toWorld(m.x, m.y);
    view.x += (after.x - before.x) * view.zoom * -1;
    view.y += (after.y - before.y) * view.zoom * -1;
  }, { passive: false });
  cv.addEventListener('click', e => {
    const m = localPos(e);
    const n = hitTest(m.x, m.y);
    if (!n) { detail.classList.remove('on'); selected = null; focus.clear(); return; }
    selected = n;
    focus = new Set([n]);
    for (const e of edges) {
      if (e.a === idxOf.get(n)) focus.add(nodes[e.b]);
      if (e.b === idxOf.get(n)) focus.add(nodes[e.a]);
    }
    const p = toScreen(n.x, n.y);
    waves.push({ x: p.x, y: p.y, r: n.size * view.zoom, life: 1 });
    n.flash = 1.4;
    dTitle.textContent = n.label;
    dMeta.textContent = n.meta + (n.kind === 'fact' ? ' · 点开看这一节原文' : '');
    dPre.textContent = n.preview || (n.kind === 'tag' ? 'JOURNAL 里带这个标签的事件，共 ' + n.meta.split(' ')[0] + ' 条。' : '（无预览内容）');
    detail.classList.add('on');
  });
  function clearFocus() { detail.classList.remove('on'); selected = null; focus.clear(); }
  document.getElementById('dx').addEventListener('click', clearFocus);
  window.addEventListener('keydown', e => { if (e.key === 'Escape') clearFocus(); });

  /* ───── 面板 ───── */
  function kb(n) { return (n / 1024).toFixed(1) + ' KB'; }
  function buildPanels() {
    document.getElementById('files').innerHTML = D.files.map(f => `
      <div class="card"><div class="n"><span>${f.name}</span><span>${kb(f.bytes)}</span></div>
      <div class="m">${f.lines} 行 · ${f.mtime}${f.days ? ' · ' + f.days + ' 天前' : ' · 今天改过'}</div></div>`).join('');

    const maxB = Math.max(...D.fact.map(s => s.bytes), 1);
    document.getElementById('factList').innerHTML = D.fact.map(s => `
      <div class="card" data-fact="${s.title}"><div class="n"><span>${s.title}</span><span>${s.kb} KB</span></div>
      <div class="bar"><i style="width:${Math.max(4, s.bytes / maxB * 100)}%"></i></div></div>`).join('');
    document.getElementById('factList').querySelectorAll('[data-fact]').forEach(el => {
      el.addEventListener('click', () => {
        const n = nodes.find(x => x.kind === 'fact' && x.label === el.dataset.fact);
        if (n) {
          const p = toScreen(n.x, n.y);
          waves.push({ x: p.x, y: p.y, r: n.size * view.zoom, life: 1 });
          n.flash = 1.4;
          dTitle.textContent = n.label; dMeta.textContent = n.meta;
          dPre.textContent = n.preview || '（无预览）';
          detail.classList.add('on');
        }
      });
    });

    const maxT = Math.max(...D.tags.map(t => t.count), 1);
    document.getElementById('tagList').innerHTML = D.tags.map(t => {
      const h = (t.heat === undefined ? 0.5 : t.heat);
      const a = 0.28 + 0.72 * h;
      return `<div class="row" data-tag="${t.name}" title="曲线强度 S=${h}">
      <i class="dot" style="background:rgba(57,197,207,${a});box-shadow:0 0 ${4 + 12 * h}px rgba(57,197,207,${a})"></i>
      <span class="t" style="opacity:${(0.5 + 0.5 * h).toFixed(2)}">${t.name}</span><span class="c">${t.count}</span>
      <span style="width:52px;height:3px;border-radius:3px;background:rgba(90,140,200,.16)">
        <i style="display:block;height:100%;width:${t.count / maxT * 100}%;border-radius:3px;background:linear-gradient(90deg,rgba(47,166,184,${a}),rgba(126,240,255,${a}))"></i></span></div>`;
    }).join('');
    document.getElementById('tagList').querySelectorAll('[data-tag]').forEach(el => {
      el.addEventListener('click', () => {
        const n = nodes.find(x => x.kind === 'tag' && x.label === '#' + el.dataset.tag);
        if (!n) return;
        const p = toScreen(n.x, n.y);
        waves.push({ x: p.x, y: p.y, r: n.size * view.zoom, life: 1 });
        n.flash = 1.6;
        dTitle.textContent = n.label; dMeta.textContent = n.meta;
        dPre.textContent = 'JOURNAL 里带这个标签的事件，共 ' + n.meta.split(' ')[0] + ' 条。';
        detail.classList.add('on');
      });
    });

    document.getElementById('recent').innerHTML = D.recent.map(r => `
      <div class="entry"><b>${r.when}</b> · ${r.tags.map(t => '#' + t).join(' ')}<br>${r.text}</div>`).join('');

    document.getElementById('c1').textContent = nodes.length;
    document.getElementById('c2').textContent = edges.length;
    document.getElementById('c3').textContent = '今天 +' + D.journal.today;
    document.getElementById('c4').textContent = 'JOURNAL ' + D.journal.count + ' 条 · ' + D.journal.first + ' → ' + D.journal.last;
  }

  /* ───── 尺寸 & 启动 ───── */
  function resize() {
    const r = cv.getBoundingClientRect();
    DPR = Math.min(2, window.devicePixelRatio || 1);
    W = r.width; H = r.height;
    cv.width = Math.round(W * DPR); cv.height = Math.round(H * DPR);
    g.setTransform(DPR, 0, 0, DPR, 0, 0);
    computeFit();
  }
  window.addEventListener('resize', resize);

  document.getElementById('replay').addEventListener('click', () => {
    seed(); simulate(900); computeFit(); pulses.length = 0; waves.length = 0;
  });
  document.getElementById('toggleLabels').addEventListener('click', ev => {
    showTagLabels = !showTagLabels;
    ev.target.textContent = showTagLabels ? '隐藏标签' : '显示标签';
  });
  function paintLegend() {
    document.querySelectorAll('#legend i').forEach(el => {
      const c = COL[el.dataset.tone] || '#888';
      el.style.background = c; el.style.color = c;
    });
  }
  document.getElementById('theme').addEventListener('click', ev => {
    themeName = themeName === 'cool' ? 'warm' : 'cool';
    COL = THEMES[themeName];
    for (const n of nodes) n.color = COL[n.tone];
    nodes[0].color = COL.core;
    paintLegend();
    ev.target.textContent = themeName === 'cool' ? '暖色' : '冷色';
  });

  resize();
  buildPanels();
  paintLegend();
  seed();
  simulate(1200);
  computeFit();
  requestAnimationFrame(t => { last = t; requestAnimationFrame(frame); });
})();
</script>
</body>
</html>
"""


AUTO_REFRESH_JS = """
<script>
(function () {
  const KEY = '__KEY__';
  const v = window.__view || null;
  function save() {
    if (!v) return;
    try { sessionStorage.setItem(KEY, JSON.stringify({angle: v.angle, zoom: v.zoom, x: v.x, y: v.y})); } catch (e) {}
  }
  try {
    const s = JSON.parse(sessionStorage.getItem(KEY) || 'null');
    if (s && v) {
      if (s.angle !== undefined) v.angle = s.angle;
      if (s.zoom) v.zoom = s.zoom;
      if (s.x !== undefined) v.x = s.x;
      if (s.y !== undefined) v.y = s.y;
    }
  } catch (e) {}
  window.addEventListener('pointerup', save);
  window.addEventListener('wheel', function () {
    clearTimeout(window.__saveT);
    window.__saveT = setTimeout(save, 250);
  }, {passive: true});
  window.addEventListener('beforeunload', save);
})();
</script>
"""

RELOAD_META = '<meta http-equiv="refresh" content="300">'


def inject_autorefresh(html: str, key: str) -> str:
    """给地图 HTML 加上：每 5 分钟自动重载（保留缩放/视角）+ 明确标注。"""
    js = AUTO_REFRESH_JS.replace("__KEY__", key)
    if "http-equiv=\"refresh\"" not in html:
        html = html.replace("</head>", RELOAD_META + "\n</head>", 1)
    if "__MAP_AUTORELOAD__" not in html:
        html = html.replace("</body>", js + "\n</body>", 1)
    return html



def set_memory_dir(d):
    """运行时指定记忆目录（MCP server / CLI 用；默认是 $MEMORY_DIR 或 ~/memory）。"""
    global MEM, OUT
    MEM = Path(d)
    OUT = MEM / "记忆脑图.html"

def main(argv=None):
    out = OUT
    args = list(sys.argv[1:] if argv is None else argv)
    if "--out" in args:
        out = Path(args[args.index("--out") + 1])
    data = build_data()
    html = TEMPLATE.replace("__DATA__", json.dumps(data, ensure_ascii=False))
    html = inject_autorefresh(html, 'mem-map-brain')
    out.write_text(html, encoding="utf-8")
    print(f"已生成: {out}  ({len(html.encode('utf-8'))/1024:.1f} KB)")
    print(f"FACT 节: {len(data['fact'])} · archive 节: {len(data['archive'])}")
    print(f"JOURNAL: {data['journal']['count']} 条，标签 {len(data['tags'])} 个，共现连线 {len(data['tagLinks'])} 条")
    return out


if __name__ == "__main__":
    main()
