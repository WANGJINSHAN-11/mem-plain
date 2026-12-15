# -*- coding: utf-8 -*-
"""
本地自检脚本：在**临时目录**里起一份记忆，走一遍完整的 MCP 握手 + 六个工具。

为什么用临时目录：测试会写入 FACT / JOURNAL，绝不能在真实记忆目录上跑
（真记忆在 ~/memory，测试跑完临时目录会被删掉）。

用法：
    .venv\\Scripts\\python.exe _test.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

# Windows 控制台默认 GBK，记忆里可能有 emoji —— 不换编码会直接 UnicodeEncodeError
for s in (sys.stdout, sys.stderr):
    try:
        s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

HERE = Path(__file__).parent
PY = HERE / ".venv" / ("Scripts" if os.name == "nt" else "bin") / ("python.exe" if os.name == "nt" else "python")
if not PY.exists():          # 没建 venv 时退回当前解释器（前提是它装了 mcp）
    PY = Path(sys.executable)

tmp = Path(tempfile.mkdtemp(prefix="memory-mcp-test-"))
env = dict(os.environ, PYTHONIOENCODING="utf-8", MEMORY_DIR=str(tmp))
print(f"测试记忆目录：{tmp}")

p = subprocess.Popen(
    [str(PY), str(HERE / "server.py")],
    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    text=True, encoding="utf-8", env=env, bufsize=1,
)


def send(obj):
    p.stdin.write(json.dumps(obj, ensure_ascii=False) + "\n")
    p.stdin.flush()


def recv():
    line = p.stdout.readline()
    return json.loads(line) if line.strip() else None


def call(i, name, args):
    send({"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {"name": name, "arguments": args}})
    r = recv()
    if r and "result" in r:
        return r["result"]["content"][0]["text"]
    return f"[错误] {str(r)[:300]}"


try:
    send({"jsonrpc": "2.0", "id": 1, "method": "initialize",
          "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                     "clientInfo": {"name": "memory-mcp-selftest", "version": "1"}}})
    r = recv()
    print("initialize ->", "OK" if r and "result" in r else r)
    send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    send({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    r = recv()
    names = [t["name"] for t in r["result"]["tools"]]
    print("tools/list ->", names)
    assert names == ["memory_read", "memory_update", "memory_append", "memory_search",
                     "memory_archive_journal", "memory_stats", "memory_brain", "memory_digest"], names

    # 1) 读一个还不存在的文件
    print("memory_read(空) ->", call(3, "memory_read", {"filename": "FACT.md"}))

    # 2) 写 FACT（旧文件不存在 ⇒ 应成功）。要写到 3KB 以上，缩水闸门才有得比
    print("memory_update ->", call(4, "memory_update", {"content": "## 身份\n第一条长期记忆，用来占位。\n" + "占位行。\n" * 400}))

    # 3) 再写一次小内容（旧内容已 > 3KB ⇒ 应被缩水闸门拒绝）
    print("memory_update(缩水) ->", call(5, "memory_update", {"content": "x"}))

    # 4) 追加事件
    print("memory_append ->", call(6, "memory_append", {"text": "自检事件 🐟", "tags": ["test"]}))

    # 5) 再追加一条几乎一样的（应被「巩固」合并，不新增条目）
    merged = call(7, "memory_append", {"text": "自检事件 🐟", "tags": ["test", "dup"]})
    print("memory_append(重复) ->", merged)
    assert "已合并" in merged, merged

    # 6) 追加一条完全不同的（应正常新增）
    print("memory_append(新) ->", call(8, "memory_append", {"text": "另一条完全不同的事件：今天下雨", "tags": ["weather"]}))

    # 7) 关键词搜索
    print("memory_search(关键词) ->", call(9, "memory_search", {"query": "自检", "limit": 3}))

    # 8) 只按 tag 过滤（query 留空）
    tag_out = call(10, "memory_search", {"tag": "weather"})
    print("memory_search(tag) ->", tag_out)
    assert "今天下雨" in tag_out, tag_out

    # 9) 按日期过滤：今天的应查得到，明天以后的查不到
    from datetime import date, timedelta
    today = date.today().isoformat()
    tomorrow = (date.today() + timedelta(days=1)).isoformat()
    d_out = call(11, "memory_search", {"after": today, "before": today})
    print("memory_search(日期=今天) ->", d_out)
    assert "自检事件" in d_out or "今天下雨" in d_out, d_out
    empty_out = call(12, "memory_search", {"after": tomorrow})
    print("memory_search(日期=明天起) ->", empty_out)
    assert "没找到" in empty_out, empty_out

    # 10) 越权读取应被拒
    print("memory_read(越权) ->", call(13, "memory_read", {"filename": "../../secret.txt"}))

    # 11) 归档文件：可读 + 搜索默认覆盖归档
    (tmp / "FACT.archive.md").write_text(
        "# FACT 归档\n\n## 归档 2026-10-24 · 10-13~10-20 流水\n\n- 旧事件：音游 IIDX33 放弃\n",
        encoding="utf-8",
    )
    arch_read = call(14, "memory_read", {"filename": "FACT.archive.md"})
    print("memory_read(归档) ->", arch_read.strip().splitlines()[-1][:60])
    assert "IIDX33" in arch_read, arch_read
    arch_hit = call(15, "memory_search", {"query": "IIDX33"})
    print("memory_search(归档) ->", arch_hit.strip().splitlines()[-1][:100])
    assert "归档文件命中" in arch_hit, arch_hit

    # 11b) 按行号读一段（v0.6.0）：只读第 4 行起的 2 行，应命中 IIDX33 且带行号头
    seg = call(19, "memory_read", {"filename": "FACT.archive.md", "offset": 4, "limit": 2})
    print("memory_read(行段) ->", seg.strip().splitlines()[:2])
    assert "第 4–5 行" in seg, seg
    assert "IIDX33" in seg, seg
    over = call(20, "memory_read", {"filename": "FACT.archive.md", "offset": 999})
    print("memory_read(越界) ->", over)
    assert "超出范围" in over, over

    # 11c) JOURNAL 条数归档（v0.7.0）：搬最老的进 JOURNAL.archive.jsonl，且归档事件照样能搜到
    jf = tmp / "JOURNAL.jsonl"
    bulk = "".join(
        json.dumps({"ts": f"2026-11-{i:02d}T00:00:00.000Z", "tags": ["bulk"], "text": f"批量事件 {i}"},
                   ensure_ascii=False) + "\n"
        for i in range(1, 13)
    )
    jf.write_text(jf.read_text(encoding="utf-8") + bulk, encoding="utf-8")
    total_before = len([l for l in jf.read_text(encoding="utf-8").splitlines() if l.strip()])
    arc = call(23, "memory_archive_journal", {"keep": 10})
    print("memory_archive_journal ->", arc.strip().splitlines()[0][:100])
    assert "归档" in arc, arc
    jarch = tmp / "JOURNAL.archive.jsonl"
    assert jarch.exists(), "归档文件没生成"
    n_arch = len([l for l in jarch.read_text(encoding="utf-8").splitlines() if l.strip()])
    n_main = len([l for l in jf.read_text(encoding="utf-8").splitlines() if l.strip()])
    print(f"   归档前 {total_before} 条 -> 主 JOURNAL {n_main} 条 / 归档 {n_arch} 条")
    assert n_main == 10, f"keep=10 后主 JOURNAL 应剩 10 条，实际 {n_main}"
    assert n_arch == total_before - 10, f"应搬走 {total_before - 10} 条，实际 {n_arch}"
    # 被搬走的那条应能通过 memory_search 找回，并标注归档
    hit_arc = call(24, "memory_search", {"query": "批量事件 2", "limit": 3})
    print("memory_search(归档事件) ->", hit_arc.strip().splitlines()[0][:100])
    assert "（归档）" in hit_arc, hit_arc
    # 再调一次：已经不超过 10 条，不应重复搬
    again = call(25, "memory_archive_journal", {"keep": 10})
    print("memory_archive_journal(重复) ->", again)
    assert "不用归档" in again, again

    # 12) 记忆体检（只读）
    stats_out = call(16, "memory_stats", {})
    print("memory_stats ->\n" + stats_out)
    assert "FACT.md" in stats_out and "JOURNAL.jsonl" in stats_out, stats_out
    assert "FACT.archive.md" in stats_out, stats_out

    # 13) 记忆脑图（v0.7.0）：内置生成器，写进 MEMORY_DIR，不联网不装依赖
    brain_out = call(26, "memory_brain", {})
    print("memory_brain(neuron) ->", brain_out.strip().splitlines()[0][:120])
    brain_html = tmp / "记忆脑图.html"
    assert brain_html.exists(), f"没生成脑图：{brain_html}"
    assert "<html" in brain_html.read_text(encoding="utf-8")[:400].lower(), "生成的不是 HTML"
    assert brain_html.stat().st_size > 5000, "脑图太小，像是空文件"
    star_out = call(27, "memory_brain", {"style": "star"})
    print("memory_brain(star) ->", star_out.strip().splitlines()[0][:120])
    assert (tmp / "记忆地图.html").exists(), "没生成星图"

    # 14) notes/ 笔记：可读 + 可搜（v0.8.0）
    (tmp / "notes").mkdir(exist_ok=True)
    (tmp / "notes" / "2026-12-12-test-notes.md").write_text(
        "# 测试笔记\n\n- 这条里有关键词 鹈鹕骑车\n", encoding="utf-8")
    note_read = call(28, "memory_read", {"filename": "notes/2026-12-12-test-notes.md"})
    print("memory_read(notes) ->", note_read.strip().splitlines()[-1][:60])
    assert "鹈鹕骑车" in note_read, note_read
    note_hit = call(29, "memory_search", {"query": "鹈鹕骑车"})
    print("memory_search(notes) ->", note_hit.strip().splitlines()[-1][:100])
    assert "notes 命中" in note_hit and "notes/2026-12-12-test-notes.md" in note_hit, note_hit
    bad_note = call(30, "memory_read", {"filename": "notes/../FACT.md"})
    print("memory_read(notes 越权) ->", bad_note)
    assert "拒绝" in bad_note, bad_note

    # 15) 摘要（开场/压缩后回顾，v0.8.0）
    dig = call(31, "memory_digest", {"recent": 3})
    print("memory_digest ->\n" + dig[:300])
    assert "FACT.md 目录" in dig and "JOURNAL" in dig and "notes/" in dig, dig

    # 16) 追加换行保护（v0.8.0）：JOURNAL 末尾缺换行时再 append，不把两条 JSON 粘成一行
    jp2 = tmp / "JOURNAL.jsonl"
    orig = jp2.read_text(encoding="utf-8").rstrip("\n")
    jp2.write_text(orig, encoding="utf-8")
    call(32, "memory_append", {"text": "换行保护测试事件", "tags": ["nl"], "merge": False})
    bad_lines = 0
    for ln in jp2.read_text(encoding="utf-8").splitlines():
        if not ln.strip():
            continue
        try:
            json.loads(ln)
        except json.JSONDecodeError:
            bad_lines += 1
    print("append 换行保护 ->", "OK" if bad_lines == 0 else f"坏行 {bad_lines}")
    assert bad_lines == 0, "追加后出现坏行（JSON 粘连）"

    print("\n全部断言通过 ✅")
finally:
    try:
        p.stdin.close()
    except Exception:
        pass
    p.terminate()
    err = p.stderr.read()
    if err.strip():
        print("\n[stderr]", err[:800])
    shutil.rmtree(tmp, ignore_errors=True)
    print("临时记忆目录已删除")
