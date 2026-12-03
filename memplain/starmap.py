#!/usr/bin/env python3
"""记忆星图生成器：读记忆目录，产出自包含 HTML（离线可开、无外部依赖）。

用法：python memory_map.py [--out 路径]
"""

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

MEM = Path(os.environ.get("MEMORY_DIR") or (Path.home() / "memory"))
OUT = MEM / "记忆地图.html"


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
            "preview": body[:1500],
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
    tags_top = sorted(tag_count.items(), key=lambda kv: -kv[1])[:14]

    today = now_local().date()
    days = [{"date": (today - timedelta(days=i)).strftime("%m-%d"), "count": 0} for i in range(29, -1, -1)]
    day_index = {d["date"]: d for d in days}
    first_day = today - timedelta(days=29)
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
        if dt.date() >= first_day:
            key = dt.date().strftime("%m-%d")
            if key in day_index:
                day_index[key]["count"] += 1

    recent = []
    for e in entries[-8:][::-1]:
        dt = parse_iso(e.get("ts"))
        recent.append({
            "when": dt.strftime("%m-%d %H:%M") if dt else "?",
            "tags": [str(t) for t in (e.get("tags") or [])][:4],
            "text": str(e.get("text", ""))[:220],
        })

    return {
        "generated": now_local().strftime("%Y-%m-%d %H:%M"),
        "memory_dir": str(MEM),
        "files": files,
        "fact_sections": parse_sections(MEM / "FACT.md"),
        "archive_sections": parse_sections(MEM / "FACT.archive.md"),
        "journal": {
            "total": len(entries),
            "today": today_count,
            "first": first_ts.strftime("%Y-%m-%d") if first_ts else "?",
            "last": last_ts.strftime("%Y-%m-%d %H:%M") if last_ts else "?",
            "tags_top": tags_top,
            "days": days,
            "recent": recent,
        },
    }


HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>记忆星图</title>
<style>
  * { box-sizing: border-box; }
  html, body { height: 100%; }
  body { margin: 0; overflow: hidden; color: #cfe3ff;
         font: 14px/1.55 "Microsoft YaHei", "Segoe UI", sans-serif;
         background:
           radial-gradient(1200px 700px at 18% 8%, rgba(56,139,253,.20), transparent 60%),
           radial-gradient(900px 600px at 82% 92%, rgba(163,113,247,.18), transparent 60%),
           radial-gradient(700px 500px at 60% 30%, rgba(57,197,207,.10), transparent 65%),
           #05070f; }
  .app { display: grid; grid-template-rows: 62px 1fr; height: 100vh; }

  /* ── 顶栏 ── */
  .hud { display: flex; align-items: center; gap: 16px; padding: 0 20px;
         border-bottom: 1px solid rgba(88,166,255,.16);
         background: linear-gradient(180deg, rgba(13,17,23,.72), rgba(13,17,23,0)); }
  .title { font-size: 19px; font-weight: 700; letter-spacing: .06em; margin: 0;
           background: linear-gradient(92deg,#7ee787,#58a6ff 45%,#a371f7 80%,#f778ba);
           -webkit-background-clip: text; background-clip: text; color: transparent;
           filter: drop-shadow(0 0 14px rgba(88,166,255,.45)); }
  .chips { display: flex; gap: 8px; flex-wrap: wrap; }
  .chip { font-size: 11px; padding: 3px 9px; border-radius: 999px; color: #9fc2ea;
          border: 1px solid rgba(88,166,255,.28); background: rgba(88,166,255,.08);
          box-shadow: inset 0 0 12px rgba(88,166,255,.08); white-space: nowrap; }
  .chip.hot { color: #7ee787; border-color: rgba(126,231,135,.4); background: rgba(126,231,135,.09); }
  .hint { margin-left: auto; font-size: 11px; color: #5b7599; }

  /* ── 主体 ── */
  .main { display: grid; grid-template-columns: 236px 1fr 300px; min-height: 0; }
  .col { overflow: auto; padding: 14px; }
  .col::-webkit-scrollbar { width: 6px; }
  .col::-webkit-scrollbar-thumb { background: rgba(88,166,255,.22); border-radius: 3px; }
  .panel { border-radius: 12px; padding: 12px; margin-bottom: 12px;
           border: 1px solid rgba(88,166,255,.14);
           background: linear-gradient(180deg, rgba(16,23,36,.75), rgba(11,16,26,.55));
           box-shadow: 0 8px 30px rgba(0,0,0,.35), inset 0 1px 0 rgba(255,255,255,.03); }
  h2 { font-size: 11px; color: #6f8cb3; letter-spacing: .14em; margin: 0 0 10px;
       font-weight: 600; text-transform: uppercase; }
  .file { margin-bottom: 10px; }
  .file .row { display: flex; justify-content: space-between; font-size: 12px; }
  .file .name { color: #cfe3ff; }
  .file .size { color: #7ee787; font-variant-numeric: tabular-nums; }
  .bar { height: 4px; background: rgba(255,255,255,.05); border-radius: 3px; margin-top: 4px; overflow: hidden; }
  .bar > i { display: block; height: 100%; border-radius: 3px; box-shadow: 0 0 8px currentColor; }
  .file .sub { font-size: 10.5px; color: #5b7599; margin-top: 3px; }
  .mini { display: flex; justify-content: space-between; font-size: 11px; color: #8aa8cc;
          padding: 3px 0; border-bottom: 1px dashed rgba(255,255,255,.05); }
  .mini b { color: #cfe3ff; font-weight: 500; }
  .tagrow { display: flex; align-items: center; gap: 7px; margin-bottom: 6px; font-size: 11.5px; }
  .tagrow .t { flex: 0 0 86px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: #8aa8cc; }
  .tagrow .b { flex: 1; height: 7px; background: rgba(255,255,255,.05); border-radius: 4px; overflow: hidden; }
  .tagrow .b > i { display: block; height: 100%; border-radius: 4px;
                   background: linear-gradient(90deg,#1f6feb,#39c5cf); box-shadow: 0 0 9px rgba(57,197,207,.55); }
  .tagrow .n { flex: 0 0 28px; text-align: right; color: #6f8cb3; font-variant-numeric: tabular-nums; }
  .recent .it { font-size: 11.5px; color: #7f9dc2; margin-bottom: 8px; line-height: 1.5; }
  .recent .it b { color: #cfe3ff; font-weight: 500; }
  .recent .it .tg { color: #7ee787; }

  /* ── 星图 ── */
  #stage { position: relative; min-width: 0; }
  #cv { display: block; width: 100%; height: 100%; cursor: grab; }
  #cv.dragging { cursor: grabbing; }
  #tip { position: absolute; pointer-events: none; padding: 5px 9px; border-radius: 8px;
         font-size: 12px; color: #e6f1ff; background: rgba(8,13,22,.92);
         border: 1px solid rgba(88,166,255,.35); box-shadow: 0 0 22px rgba(88,166,255,.28);
         opacity: 0; transform: translate(-50%, -140%); transition: opacity .12s; white-space: nowrap; }
  #detail { position: absolute; left: 18px; right: 18px; bottom: 18px; max-height: 46%;
            border-radius: 14px; padding: 14px 16px; font-size: 12.5px; overflow: auto;
            background: linear-gradient(180deg, rgba(12,18,30,.96), rgba(9,13,22,.96));
            border: 1px solid rgba(88,166,255,.3);
            box-shadow: 0 20px 60px rgba(0,0,0,.6), 0 0 40px rgba(88,166,255,.12);
            opacity: 0; pointer-events: none; transition: opacity .18s, transform .18s;
            transform: translateY(8px); }
  #detail.on { opacity: 1; pointer-events: auto; transform: none; }
  #detail .dt { color: #7ee787; font-weight: 700; font-size: 14px; margin-bottom: 3px; }
  #detail .dm { color: #6f8cb3; font-size: 11px; margin-bottom: 8px; }
  #detail pre { margin: 0; white-space: pre-wrap; word-break: break-word; color: #cfe3ff;
                font: 12px/1.6 "Consolas", "Microsoft YaHei", monospace; }
  #detail .x { position: absolute; right: 14px; top: 10px; color: #5b7599; cursor: pointer; font-size: 15px; }
  #legend { position: absolute; left: 20px; bottom: 16px; display: flex; gap: 16px; flex-wrap: wrap;
            font-size: 11px; color: #6f8cb3; pointer-events: none; }
  #legend i { display: inline-block; width: 8px; height: 8px; border-radius: 50%; margin-right: 5px;
              vertical-align: middle; box-shadow: 0 0 8px currentColor; }
</style>
</head>
<body>
<div class="app">
  <div class="hud">
    <h1 class="title">✦ 记忆星图</h1>
    <div class="chips" id="chips"></div>
    <a class="link" href="记忆脑图.html" style="font-size:11.5px;color:#a8c6e8;padding:5px 11px;border-radius:8px;text-decoration:none;border:1px solid rgba(110,160,220,.28);background:rgba(20,38,64,.5)">切到脑图 →</a>
    <span class="hint">拖拽旋转 · 滚轮缩放 · 点天体看内容 · Esc 关闭</span>
  </div>
  <div class="main">
    <div class="col" id="left"></div>
    <div id="stage">
      <canvas id="cv"></canvas>
      <div id="tip"></div>
      <div id="legend">
        <span><i style="background:#7ee787;color:#7ee787"></i>FACT 核心</span>
        <span><i style="background:#58a6ff;color:#58a6ff"></i>FACT 一节</span>
        <span><i style="background:#a371f7;color:#a371f7"></i>第二节环</span>
        <span><i style="background:#8b949e;color:#8b949e"></i>归档原段</span>
        <span><i style="background:#39c5cf;color:#39c5cf"></i>JOURNAL 标签</span>
      </div>
      <div id="detail"><span class="x">✕</span><div class="dt"></div><div class="dm"></div><pre></pre></div>
    </div>
    <div class="col" id="right"></div>
  </div>
</div>
<script id="data" type="application/json">__DATA__</script>
<script>
const D = JSON.parse(document.getElementById('data').textContent);
const J = D.journal;

/* ───────────── 顶栏 chips ───────────── */
document.getElementById('chips').innerHTML = `
  <span class="chip">${D.files.length} 个记忆文件</span>
  <span class="chip">FACT ${D.fact_sections.length} 节</span>
  <span class="chip">归档 ${D.archive_sections.length} 节</span>
  <span class="chip">JOURNAL ${J.total} 条</span>
  <span class="chip hot">今天 +${J.today}</span>
  <span class="chip">${J.first} → ${J.last}</span>
  <span class="chip">${D.generated} 生成</span>`;

/* ───────────── 左栏 ───────────── */
const maxB = Math.max(...D.files.map(f => f.bytes), 1);
const FCOL = ['#58a6ff', '#8b949e', '#39c5cf', '#a371f7', '#7ee787'];
document.getElementById('left').innerHTML = `
  <div class="panel">
    <h2>记忆文件</h2>
    ${D.files.map((f, i) => `
      <div class="file">
        <div class="row"><span class="name">${f.name}</span><span class="size">${(f.bytes/1024).toFixed(1)} KB</span></div>
        <div class="bar"><i style="width:${(f.bytes/maxB*100).toFixed(1)}%;background:${FCOL[i%FCOL.length]};color:${FCOL[i%FCOL.length]}"></i></div>
        <div class="sub">${f.lines} 行 · ${f.days === 0 ? '今天改过' : f.days + ' 天前'}</div>
      </div>`).join('')}
  </div>
  <div class="panel">
    <h2>FACT 结构</h2>
    ${D.fact_sections.slice().sort((a,b)=>b.bytes-a.bytes).map(s => `
      <div class="mini"><span>${s.title.length > 13 ? s.title.slice(0,13) + '…' : s.title}</span>
      <b>${(s.bytes/1024).toFixed(1)}K</b></div>`).join('')}
  </div>
  <div class="panel">
    <h2>归档层</h2>
    ${D.archive_sections.map(s => `<div class="mini"><span>${s.title.replace(/^归档\\s*[\\d.\\-]+\\s*·\\s*/, '')}</span><b>${(s.bytes/1024).toFixed(1)}K</b></div>`).join('')}
  </div>`;

/* ───────────── 右栏 ───────────── */
const maxT = Math.max(...J.tags_top.map(t => t[1]), 1);
document.getElementById('right').innerHTML = `
  <div class="panel">
    <h2>JOURNAL 标签星云</h2>
    ${J.tags_top.map(([t, n]) => `
      <div class="tagrow"><span class="t">${t}</span><span class="b"><i style="width:${(n/maxT*100).toFixed(0)}%"></i></span><span class="n">${n}</span></div>`).join('')}
  </div>
  <div class="panel">
    <h2>最近 30 天</h2>
    <canvas id="spark" style="width:100%;height:54px;display:block"></canvas>
  </div>
  <div class="panel recent">
    <h2>最近 8 条</h2>
    ${J.recent.map(r => `<div class="it"><b>${r.when}</b> <span class="tg">${r.tags.map(t=>'#'+t).join(' ')}</span><br>${r.text.slice(0,80)}…</div>`).join('')}
  </div>`;

(function spark() {
  const c = document.getElementById('spark');
  const dpr = window.devicePixelRatio || 1;
  const W = c.clientWidth || 250, H = 54;
  c.width = W * dpr; c.height = H * dpr;
  const g2 = c.getContext('2d'); g2.scale(dpr, dpr);
  const days = J.days, max = Math.max(...days.map(d => d.count), 1);
  const bw = W / days.length;
  days.forEach((d, i) => {
    const h = Math.max(1.5, d.count / max * (H - 8));
    const grd = g2.createLinearGradient(0, H - h, 0, H);
    grd.addColorStop(0, d.count ? '#39c5cf' : '#2a3a52');
    grd.addColorStop(1, d.count ? '#1f6feb' : '#1a2434');
    g2.fillStyle = grd;
    g2.fillRect(i * bw + 0.8, H - h, Math.max(1.6, bw - 2), h);
  });
})();

/* ───────────── 星图引擎 ───────────── */
const cv = document.getElementById('cv'), g = cv.getContext('2d');
const tip = document.getElementById('tip'), detail = document.getElementById('detail');
let W = 0, H = 0, cx = 0, cy = 0;
const view = { angle: 0, zoom: 1, drag: false, px: 0, spin: 0 };
  window.__view = view;  // 供自动刷新脚本保存/恢复视角
let objs = [], stars = [], shoots = [], ripples = [], hovered = null, selected = null;
const mouse = { x: -9e3, y: -9e3 };

function resize() {
  const dpr = Math.min(2, window.devicePixelRatio || 1);
  W = cv.clientWidth; H = cv.clientHeight;
  cv.width = W * dpr; cv.height = H * dpr;
  g.setTransform(dpr, 0, 0, dpr, 0, 0);
  cx = W / 2; cy = H / 2 + 6;
}
const R = () => Math.min(W, H);

function build() {
  objs = [];
  const fact = D.files.find(f => f.name === 'FACT.md') || { bytes: 1, lines: 0 };
  objs.push({ kind: 'core', label: 'FACT 核心', size: 26 + 30 * Math.sqrt(fact.bytes / 48000),
              orbit: 0, ang: 0, spd: 0, color: '#7ee787',
              meta: `${(fact.bytes/1024).toFixed(1)} KB · ${fact.lines} 行 · 每次会话整份注入`,
              preview: '一切"现在仍然成立"的事都在这里：身份、偏好、当前阶段、结论性规律、环境与约定。' });
  const maxF = Math.max(...D.fact_sections.map(s => s.bytes), 1);
  D.fact_sections.forEach((s, i) => {
    const ring = i < 12 ? 1 : 2;
    const per = ring === 1 ? 12 : Math.max(1, D.fact_sections.length - 12);
    objs.push({ kind: 'fact', label: s.title,
                size: 5 + 24 * Math.sqrt(s.bytes / maxF),
                orbit: R() * (ring === 1 ? 0.27 : 0.42),
                ang: (i % per) * (Math.PI * 2 / per) + (ring === 2 ? 0.5 : 0),
                spd: (ring === 1 ? 0.055 : 0.032), color: ring === 1 ? '#58a6ff' : '#a371f7',
                meta: `${(s.bytes/1024).toFixed(1)} KB · ${s.lines} 行`, preview: s.preview });
  });
  const maxA = Math.max(...D.archive_sections.map(s => s.bytes), 1);
  D.archive_sections.forEach((s, i) => {
    const n = Math.max(1, D.archive_sections.length);
    objs.push({ kind: 'archive', label: s.title.replace(/^归档\s*[\d.\-]+\s*·\s*/, ''),
                size: 4 + 12 * Math.sqrt(s.bytes / maxA),
                orbit: R() * 0.55, ang: i * (Math.PI * 2 / n) + 0.25,
                spd: -0.018, color: '#8b949e',
                meta: `归档 · ${(s.bytes/1024).toFixed(1)} KB`, preview: s.preview });
  });
  const maxT = Math.max(...J.tags_top.map(t => t[1]), 1);
  J.tags_top.forEach(([t, n], i) => {
    const N = Math.max(1, J.tags_top.length);
    objs.push({ kind: 'tag', label: '#' + t, size: 2.6 + 8 * Math.sqrt(n / maxT),
                orbit: R() * 0.66, ang: i * (Math.PI * 2 / N) + 0.8,
                spd: 0.026, color: '#39c5cf',
                meta: `#${t} · ${n} 条`, preview: `这个标签在 JOURNAL 里出现 ${n} 次。` });
  });
  stars = Array.from({ length: 150 }, () => ({
    x: Math.random() * W, y: Math.random() * H,
    r: Math.random() * 1.2 + 0.25,
    p: Math.random() * 6.283, s: 0.6 + Math.random() * 0.9,
  }));
}

function posOf(o, t) {
  const a = o.ang + t * o.spd + view.angle;
  const rx = o.orbit * view.zoom, ry = o.orbit * 0.6 * view.zoom;
  return { x: cx + Math.cos(a) * rx, y: cy + Math.sin(a) * ry, a };
}

function drawOrbits(t) {
  const rings = [0.21, 0.33, 0.44, 0.53];
  rings.forEach((rf, i) => {
    const rx = R() * rf * view.zoom, ry = rx * 0.6;
    g.save();
    g.beginPath();
    g.ellipse(cx, cy, rx, ry, 0, 0, 6.2832);
    g.strokeStyle = `rgba(88,166,255,${0.10 - i * 0.015})`;
    g.lineWidth = 1;
    g.stroke();
    g.restore();
    // 轨道流动光点
    const a = t * (0.35 - i * 0.05) + i * 1.7 + view.angle;
    const fx = cx + Math.cos(a) * rx, fy = cy + Math.sin(a) * ry;
    g.beginPath();
    g.arc(fx, fy, 1.9, 0, 6.2832);
    g.fillStyle = 'rgba(126,231,135,.85)';
    g.shadowColor = '#7ee787'; g.shadowBlur = 12;
    g.fill(); g.shadowBlur = 0;
  });
}

function drawCore(t) {
  const core = objs[0];
  const pulse = 1 + 0.05 * Math.sin(t * 1.6) + Math.min(0.12, J.today * 0.01);
  const r = core.size * view.zoom * pulse;
  // 外层光晕
  const halo = g.createRadialGradient(cx, cy, r * 0.6, cx, cy, r * 3.4);
  halo.addColorStop(0, 'rgba(126,231,135,.28)');
  halo.addColorStop(0.45, 'rgba(56,139,253,.10)');
  halo.addColorStop(1, 'rgba(56,139,253,0)');
  g.fillStyle = halo;
  g.beginPath(); g.arc(cx, cy, r * 3.4, 0, 6.2832); g.fill();
  // 核心球
  const grd = g.createRadialGradient(cx - r * 0.3, cy - r * 0.35, r * 0.1, cx, cy, r);
  grd.addColorStop(0, '#eaffef');
  grd.addColorStop(0.35, '#7ee787');
  grd.addColorStop(1, '#1f6feb');
  g.beginPath(); g.arc(cx, cy, r, 0, 6.2832);
  g.fillStyle = grd;
  g.shadowColor = 'rgba(126,231,135,.9)'; g.shadowBlur = 46;
  g.fill(); g.shadowBlur = 0;
  // 旋转弧环
  for (let k = 0; k < 3; k++) {
    const rr = r * (1.5 + k * 0.42);
    const a0 = t * (0.7 - k * 0.16) + k * 2.1;
    g.beginPath();
    g.ellipse(cx, cy, rr, rr * 0.62, t * 0.12 * (k + 1) * 0.2, a0, a0 + 1.5 + k * 0.6);
    g.strokeStyle = ['rgba(126,231,135,.55)', 'rgba(88,166,255,.42)', 'rgba(163,113,247,.32)'][k];
    g.lineWidth = 1.6;
    g.stroke();
  }
  // 中心文字
  g.fillStyle = 'rgba(5,10,18,.85)';
  g.font = '700 11px "Microsoft YaHei"';
  g.textAlign = 'center'; g.textBaseline = 'middle';
  g.fillText('FACT', cx, cy);
}

function glowDot(x, y, r, color, blur) {
  g.beginPath(); g.arc(x, y, r, 0, 6.2832);
  const grd = g.createRadialGradient(x - r * 0.3, y - r * 0.35, r * 0.15, x, y, r);
  grd.addColorStop(0, '#ffffff');
  grd.addColorStop(0.35, color);
  grd.addColorStop(1, color + '22');
  g.fillStyle = grd;
  g.shadowColor = color; g.shadowBlur = blur;
  g.fill(); g.shadowBlur = 0;
  g.strokeStyle = 'rgba(230,244,255,.35)'; g.lineWidth = .8; g.stroke();
}

function drawConstellations(t) {
  const group = { 1: [], 2: [], a: [], g: [] };
  for (const o of objs) {
    if (o.kind === 'fact') group[o.ring === 2 ? 2 : 1].push(o);
    else if (o.kind === 'archive') group.a.push(o);
    else if (o.kind === 'tag') group.g.push(o);
  }
  for (const k in group) {
    const arr = group[k];
    if (arr.length < 2) continue;
    g.beginPath();
    for (let i = 0; i < arr.length; i++) {
      const p = posOf(arr[i], t);
      if (i === 0) g.moveTo(p.x, p.y); else g.lineTo(p.x, p.y);
    }
    g.closePath();
    g.strokeStyle = 'rgba(122,168,255,.085)';
    g.lineWidth = 1;
    g.stroke();
  }
}

function drawRipples(dt) {
  ripples = ripples.filter(r => r.life > 0);
  for (const r of ripples) {
    r.r += dt * 420; r.life -= dt * 1.35;
    if (r.life <= 0) continue;
    g.beginPath(); g.arc(r.x, r.y, r.r, 0, 6.2832);
    g.strokeStyle = `rgba(126,231,135,${0.55 * r.life})`;
    g.lineWidth = 1.8; g.stroke();
  }
}

function drawMeteors(dt, t) {
  if (Math.random() < 0.012) {
    shoots.push({ x: Math.random() * W * 1.2 - W * 0.1, y: Math.random() * H * 0.5,
                  vx: 380 + Math.random() * 260, vy: 130 + Math.random() * 90, life: 1 });
  }
  shoots = shoots.filter(s => s.life > 0);
  for (const s of shoots) {
    s.x += s.vx * dt; s.y += s.vy * dt; s.life -= dt * 0.9;
    const grd = g.createLinearGradient(s.x, s.y, s.x - s.vx * 0.09, s.y - s.vy * 0.09);
    grd.addColorStop(0, `rgba(200,240,255,${0.85 * s.life})`);
    grd.addColorStop(1, 'rgba(200,240,255,0)');
    g.strokeStyle = grd; g.lineWidth = 1.7;
    g.beginPath(); g.moveTo(s.x, s.y);
    g.lineTo(s.x - s.vx * 0.09, s.y - s.vy * 0.09); g.stroke();
  }
}

let last = performance.now();
function frame(now) {
  const dt = Math.min(0.05, (now - last) / 1000); last = now;
  const t = (now - (window.__t0 || (window.__t0 = now))) / 1000;
  if (!view.drag) view.angle += dt * 0.05;

  // 星空拖影
  g.fillStyle = 'rgba(5,7,15,.30)';
  g.fillRect(0, 0, W, H);

  // 星尘
  for (const s of stars) {
    const a = 0.28 + 0.42 * (0.5 + 0.5 * Math.sin(t * s.s + s.p));
    g.beginPath(); g.arc(s.x, s.y, s.r, 0, 6.2832);
    g.fillStyle = `rgba(200,225,255,${a})`;
    g.fill();
  }

  drawOrbits(t);
  drawConstellations(t);
  drawCore(t);
  drawMeteors(dt, t);
  drawRipples(dt);

  // 天体
  hovered = null;
  const labels = [];
  for (const o of objs) {
    if (o.kind === 'core') continue;
    const p = posOf(o, t);
    const r = o.size * view.zoom * (1 + 0.06 * Math.sin(t * 1.3 + o.ang));
    const dist = (mouse.x - p.x) ** 2 + (mouse.y - p.y) ** 2;
    const hit = dist <= Math.max(r + 6, 14) ** 2;
    if (hit) hovered = o;
    glowDot(p.x, p.y, hit ? r * 1.18 : r, o.color, hit ? 34 : 16);
    if (o.kind === 'tag') {
      if (hit) labels.push({ x: p.x, y: p.y + r + 11, size: 11, text: '#' + o.label.replace(/^#/, ''), hit: true });
    } else {
      const fs = Math.min(11.5, Math.max(9, r * 0.44));
      if (r > 10 || hit) labels.push({
        x: p.x, y: p.y + r + fs + 3, size: fs,
        text: o.label.length > 11 ? o.label.slice(0, 11) + '…' : o.label, hit,
      });
    }
  }

  // 标签：按大小优先，互相避让
  labels.sort((a, b) => b.size - a.size);
  const boxes = [];
  for (const l of labels) {
    g.font = '600 ' + l.size + 'px "Microsoft YaHei"';
    const w = g.measureText(l.text).width, h = l.size + 4;
    const x0 = l.x - w / 2 - 3, y0 = l.y - h / 2;
    if (boxes.some(b => x0 < b.x + b.w && x0 + w + 6 > b.x && y0 < b.y + b.h && y0 + h > b.y)) continue;
    boxes.push({ x: x0, y: y0, w: w + 6, h });
    g.textAlign = 'center'; g.textBaseline = 'middle';
    g.fillStyle = l.hit ? '#ffffff' : 'rgba(198,220,248,.8)';
    g.shadowColor = 'rgba(0,0,0,.9)'; g.shadowBlur = 6;
    g.fillText(l.text, Math.max(24, Math.min(W - 24, l.x)), l.y + 1);
    g.shadowBlur = 0;
  }

  if (hovered) {
    tip.style.opacity = 1;
    tip.style.left = (hovered === objs[0] ? cx : mouse.x) + 'px';
    tip.style.top = mouse.y + 'px';
    tip.textContent = hovered.label + '  ·  ' + hovered.meta;
  } else {
    tip.style.opacity = 0;
  }

  requestAnimationFrame(frame);
}

/* ───────────── 交互 ───────────── */
function localPos(e) {
  const r = cv.getBoundingClientRect();
  return { x: e.clientX - r.left, y: e.clientY - r.top };
}
cv.addEventListener('mousemove', e => {
  const p = localPos(e); mouse.x = p.x; mouse.y = p.y;
  if (view.drag) {
    view.angle += (p.x - view.px) * 0.006;
    view.px = p.x;
  }
});
cv.addEventListener('mousedown', e => { const p = localPos(e); view.drag = true; view.px = p.x; cv.classList.add('dragging'); });
window.addEventListener('mouseup', () => { view.drag = false; cv.classList.remove('dragging'); });
cv.addEventListener('mouseleave', () => { mouse.x = mouse.y = -9e3; });
cv.addEventListener('wheel', e => {
  e.preventDefault();
  view.zoom = Math.min(1.7, Math.max(0.55, view.zoom * (e.deltaY > 0 ? 0.93 : 1.07)));
}, { passive: false });

cv.addEventListener('click', () => {
  const target = hovered;
  if (!target) { detail.classList.remove('on'); selected = null; return; }
  selected = target;
  ripples.push({ x: mouse.x, y: mouse.y, r: 4, life: 1 });
  detail.classList.add('on');
  detail.querySelector('.dt').textContent = target.label;
  detail.querySelector('.dm').textContent = target.meta;
  detail.querySelector('pre').textContent = target.preview || '（这一层没有正文，只有统计）';
});
detail.querySelector('.x').addEventListener('click', () => detail.classList.remove('on'));
document.addEventListener('keydown', e => { if (e.key === 'Escape') detail.classList.remove('on'); });

window.addEventListener('resize', () => { resize(); build(); });

resize(); build();
requestAnimationFrame(frame);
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
    OUT = MEM / "记忆地图.html"


def main(argv=None):
    out = OUT
    args = list(sys.argv[1:] if argv is None else argv)
    if "--out" in args:
        out = Path(args[args.index("--out") + 1])
    data = build_data()
    html = HTML.replace("__DATA__", json.dumps(data, ensure_ascii=False))
    out.parent.mkdir(parents=True, exist_ok=True)
    html = inject_autorefresh(html, 'mem-map-star')
    out.write_text(html, encoding="utf-8")
    j = data["journal"]
    print(f"已生成: {out}  ({out.stat().st_size / 1024:.1f} KB)")
    print(f"FACT 节: {len(data['fact_sections'])} · archive 节: {len(data['archive_sections'])}")
    print(f"JOURNAL: {j['total']} 条（今天 +{j['today']}），标签 {len(j['tags_top'])} 个")
    return out


if __name__ == "__main__":
    main()
