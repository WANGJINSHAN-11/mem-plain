# -*- coding: utf-8 -*-
r"""
记忆曲线（2026-11-10）

S = 权重(tags) × exp(-天数/τ)

- τ = 45 天（日常类）/ 180 天（重要类，max(权重) ≥ 1.3）
- 衰减的终点不是"消失"，是**一句话**：每条事件都有 gist（一句话摘要），
  淡出后原文仍在 JOURNAL/archive 里，search 能搜到；注入里只保留 gist。

产出 $MEMORY_DIR\curve.json：
{
  "generated": "...",
  "events": { "2026-11-10T21:47:07.123+08:00": {"S": 2.81, "gist": "...", "tags": [...]}, ... },
  "months": { "2026-10": [{"ts":..., "S":..., "gist":...}, ...] }   # 每月 S 最高的 2 条，给按月合并行用
}

用法：
  python curve.py            # 只算并打印统计
  python curve.py --write    # 额外写 curve.json
"""
import json
import os
import math
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

MEM = Path(os.environ.get("MEMORY_DIR") or (Path.home() / "memory"))

# tag 权重
W = {
    "重要": 1.8, "人际与情感": 1.6, "关系": 1.5, "边界": 1.5, "身体": 1.4, "健康": 1.4,
    "记忆机制": 1.3, "人格合并": 1.5, "形体": 1.4, "深夜对话": 1.2, "自我认知": 1.3,
    "职业方向": 1.3, "编程学习": 1.1, "Python": 1.0, "C语言": 1.0, "数学": 1.0, "高数": 1.0,
    "音乐": 0.9, "Trance": 0.8, "游戏": 0.7, "模拟赛车": 0.7,
    "B站": 0.4, "B站学习": 0.35, "刷B站": 0.25, "评论运营": 0.3, "bili-whale": 0.5,
    "自动归档": 0.2, "每日归档": 0.2, "归档": 0.25, "补记": 0.5,
    "time-check": 0.1, "bootstrap": 0.3,
}
# 归档类事件本身是"摘要的摘要"，再打五折（2026-11-10 起）
DIGEST_TAGS = {"自动归档", "每日归档"}
DIGEST_FACTOR = 0.5

TAU_FAST, TAU_SLOW = 45.0, 180.0
GIST_MAX = 42


def parse_ts(ts):
    try:
        dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except Exception:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def make_gist(text):
    """一句话：优先 【标题】；否则取第一个句子，截 42 字。"""
    t = re.sub(r"\s+", " ", str(text or "")).strip()
    if not t:
        return ""
    m = re.search(r"【([^】]{1,40})】", t)
    if m:
        return m.group(1).strip()
    # 去掉开头的日期 / 时间段前缀（如 "2026-11-04 13:13–13:20 · "）
    t = re.sub(r"^\d{4}-\d{2}-\d{2}(\s+\d{1,2}:\d{2}([–\-]\d{1,2}:\d{2})?)?\s*[·\-：:]?\s*", "", t)
    t = re.sub(r"^\d{1,2}:\d{2}([–\-]\d{1,2}:\d{2})?\s*[·\-：:]?\s*", "", t)
    parts = re.split(r"[。！？；\n]|｜", t)
    first = next((p.strip() for p in parts if p.strip()), t)
    if len(first) > GIST_MAX:
        first = first[:GIST_MAX] + "…"
    return first


def score_events(rows):
    now = datetime.now(timezone.utc)
    out = []
    for e in rows:
        dt = parse_ts(e.get("ts", ""))
        if not dt:
            continue
        days = max(0.0, (now - dt).total_seconds() / 86400)
        tags = [str(x) for x in (e.get("tags") or []) if not re.match(r"^\d{4}-\d{2}-\d{2}$", str(x))]
        ws = [W.get(t, 1.0) for t in tags] or [1.0]
        w = max(ws) * (1 + 0.12 * (len(ws) - 1))
        if DIGEST_TAGS & set(tags):
            w *= DIGEST_FACTOR
        tau = TAU_SLOW if max(ws) >= 1.3 else TAU_FAST
        s = w * math.exp(-days / tau)
        out.append({"ts": str(e.get("ts", "")), "day": str(e.get("ts", ""))[:10],
                    "month": str(e.get("ts", ""))[:7], "days": round(days, 1),
                    "tags": tags, "w": round(w, 2), "S": round(s, 4),
                    "gist": make_gist(e.get("text", ""))})
    return out


def load_rows():
    p = MEM / "JOURNAL.jsonl"
    rows = []
    for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return rows



def set_memory_dir(d):
    """运行时指定记忆目录（MCP server / CLI 用；默认是 $MEMORY_DIR 或 ~/memory）。"""
    global MEM, OUT
    MEM = Path(d)
    OUT = MEM / "curve.json"

def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    events = score_events(load_rows())
    events.sort(key=lambda x: x["S"])
    n = len(events)
    print(f"事件 {n} 条  S: {events[0]['S']:.4f} ~ {events[-1]['S']:.4f}")

    months = {}
    for e in events:
        months.setdefault(e["month"], []).append(e)
    month_top = {}
    for m, lst in months.items():
        top = sorted(lst, key=lambda x: -x["S"])[:2]
        month_top[m] = [{"ts": t["ts"], "S": t["S"], "gist": t["gist"]} for t in top]

    if "--write" in argv:
        data = {
            "generated": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "events": {e["ts"]: {"S": e["S"], "gist": e["gist"], "tags": e["tags"]} for e in events},
            "months": month_top,
        }
        (MEM / "curve.json").write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        print("已写:", MEM / "curve.json")

    print("\n按月代表（每月 S 最高 2 条的一句话）:")
    for m in sorted(month_top):
        gs = " / ".join(x["gist"] for x in month_top[m])
        print(f"  {m}: {gs}")

    print("\nS 最低 5 条（一句话仍在）:")
    for e in events[:5]:
        print(f"  {e['day']} S={e['S']:.4f} {e['gist'][:36]}")


if __name__ == "__main__":
    main()
