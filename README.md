# memplain

> 让 AI 记住你，但记忆存在**你自己磁盘上的文本文件**里。
> Local-first, plain-text long-term memory for any MCP client.

<p>
  <img alt="Python" src="https://img.shields.io/badge/python-%E2%89%A53.10-blue">
  <img alt="License" src="https://img.shields.io/badge/license-MIT-green">
  <img alt="MCP" src="https://img.shields.io/badge/MCP-2.x-purple">
</p>

[![Glama score](https://glama.ai/mcp/servers/WANGJINSHAN-11/mem-plain/badges/score.svg)](https://glama.ai/mcp/servers/WANGJINSHAN-11/mem-plain)

---

## 安装

```bash
pip install memplain
```

或者从源码装（开发用）：

```bash
git clone https://github.com/WANGJINSHAN-11/mem-plain.git
cd mem-plain
pip install -e .
```

装完有两个入口，效果一样：

```bash
memplain                              # 命令行脚本
python -m memplain                    # 模块方式
```

### 可选：语义检索（向量）

不装也能用（纯关键词）。想要「意思相近但字面不同也能搜到」，再装可选依赖和一个 24MB 的中文小模型：

```bash
pip install "memplain[semantic]"      # numpy + onnxruntime + tokenizers
memplain-embed download               # 从 hf-mirror 下载 bge-small-zh-v1.5（量化 ONNX，~24MB）
memplain-embed build                  # 给当前记忆目录建/更新向量库（之后增量自动维护）
```

模型在 `~/.memplain/models/bge-small-zh-v1.5/`，向量在 `<记忆目录>/.index/vectors.db`（派生缓存，删了会重建）。
装好后 `memory_search` 是**词法优先 + 候选内语义重排**：关键词命中的候选按「词法分 + 0.5×余弦」重排（只改顺序，不加新条目）；关键词一条都没命中时才用向量相似度兜底。`semantic=False` 可关掉。没有模型 / 没装依赖时静默退回纯词法，行为不变。

## English quick start

A **local-first, plain-text long-term memory server** for any MCP client (Cherry Studio, Claude Desktop, DeepSeek Harness, …). Memory lives in four human-readable files under `MEMORY_DIR` — `FACT.md`, `JOURNAL.jsonl`, `SOUL.md`, `USER.md` — so you can open, edit, back up and `git diff` it.

- No external database, no required network calls. (v0.9.0 adds a local SQLite *derived* index under `<MEMORY_DIR>/.index/` — a deletable cache, never the source of truth. v0.10.0 adds an *optional* local semantic layer: `pip install "memplain[semantic]"`, then `memplain-embed download`; without it search stays keyword-only.)
- Ten tools: `memory_read`, `memory_update`, `memory_append`, `memory_search`, `memory_recall`, `memory_stats`, `memory_archive_journal`, `memory_brain`, `memory_digest`, `memory_feedback`.
- Portable paths: `MEMORY_DIR` env var; memory is plain files, so it syncs by `git` alone.
- Safety: shrink protection on `FACT.md` (refuses writes that shrink it below 1 KB or to less than 1/3 of its size), automatic `*.bak-<timestamp>` backup before every overwrite, read whitelist.
- Requires Python ≥ 3.10 and `mcp >= 2.3.0`.

```bash
git clone https://github.com/WANGJINSHAN-11/mem-plain.git
cd mem-plain
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt   # macOS/Linux: .venv/bin/python
```

Client config for any MCP client — command = venv python, args = [`server.py`], env = `MEMORY_DIR`:

```json
{
  "mcpServers": {
    "memory": {
      "command": "C:\\path\\to\\mem-plain\\.venv\\Scripts\\python.exe",
      "args": ["C:\\path\\to\\mem-plain\\server.py"],
      "env": { "MEMORY_DIR": "D:\\memory" }
    }
  }
}
```

Ready-made configs for Cherry Studio / Claude Desktop / DeepSeek Harness are in [`examples/`](examples/).

---

## 30 秒看懂

- **记忆 = 4 个纯文本文件**（+ 可选的 `FACT.archive.md` 归档）：`FACT.md`（长期事实）、`JOURNAL.jsonl`（事件流水）、`SOUL.md`（人格）、`USER.md`（用户档案）
- **工具 = 一个 MCP 服务器**：只负责读写上面这几个文件，不联网、不建库、不上云
- **结果**：Cherry Studio、Claude Desktop、DeepSeek Harness……接上**同一个目录**，就共享同一份记忆

记忆长这样（`JOURNAL.jsonl` 的一行，人眼可读，`git diff` 可看）：

```json
{"ts":"2026-10-19T06:59:54.413Z","tags":["项目","进度"],"text":"一句话结论，不抄原文。"}
```

**代码公开，数据私有。** 仓库里只有代码；记忆文件永远留在你本机，`.gitignore` 已经把它们挡死了。

---

## 它解决什么问题

每个 AI 客户端（Cherry Studio、Claude Desktop、Cursor、各种 Agent 框架）都有自己的"记忆"，但数据往往锁在平台里：
换个客户端，记忆就断了；导出是一堆看不懂的 JSON；同步全靠平台。

这个项目只做一件事：**把记忆从平台里拿出来，变成你能打开、能改、能备份、能进 git 的文本文件**，
再用 MCP 把这几个文件开放给任何客户端。

---

## 安装

### 克隆源码

```bash
git clone https://github.com/WANGJINSHAN-11/mem-plain.git
cd mem-plain

python -m venv .venv

# Windows
.venv\Scripts\pip install -r requirements.txt
# macOS / Linux
# .venv/bin/pip install -r requirements.txt

# 自检：在临时目录里跑，不碰你的真实记忆
.venv\Scripts\python.exe _test.py
```

要求：**Python ≥ 3.10**（实测 3.13.3）、**mcp ≥ 2.3.0**。
⚠️ 本版用 mcp 2.x 的 `MCPServer` 接口，**1.x 的 `FastMCP` 写法不兼容**。

---

## 接到客户端

三要素就三个字段：

| 字段 | 值 |
|---|---|
| 命令 | 仓库 venv 里的 Python：`<仓库路径>\.venv\Scripts\python.exe`（macOS/Linux 用 `.venv/bin/python`） |
| 参数 | `<仓库路径>/server.py` 的绝对路径 |
| 环境变量 | `MEMORY_DIR=<你的记忆目录>`（建议显式填，不填时默认 `~/memory`） |

### Cherry Studio / Claude Desktop / 任何 `mcpServers` 格式的客户端

```json
{
  "mcpServers": {
    "memory": {
      "command": "D:\\memory-mcp\\.venv\\Scripts\\python.exe",
      "args": ["D:\\memory-mcp\\server.py"],
      "env": { "MEMORY_DIR": "D:\\memory" }
    }
  }
}
```

### DeepSeek Harness（`cordis.patch.yml`）

```yaml
- insert:
    - id: mcp-memory
      name: '@deepseek-ai/dsh-mcp-client'
      config:
        transport: stdio
        serverName: memory
        command: 'D:\memory-mcp\.venv\Scripts\python.exe'
        args: ['D:\memory-mcp\server.py']
        env:
          MEMORY_DIR: 'D:\memory'
```

### macOS / Linux 路径对照

把上面的 Python 换成 `<仓库路径>/.venv/bin/python`、`server.py` 换成 `<仓库路径>/server.py` 即可。
`examples/` 里有三个现成文件：`cherry-studio.json`、`claude-desktop.json`、`deepseek-harness.patch.yml`。

> ⚠️ **多个客户端同时开着时**：v0.9.0 起所有写入口（`memory_update` / `memory_append` / `memory_archive_journal` /
> 底层 `write_text` / `append_lines`）都走跨进程写锁（`.memory.lock`，Windows `msvcrt` / POSIX `fcntl`，同线程可重入），
> 读-改-写整段互斥；仍建议同一时间只让一个客户端整篇写 `FACT.md`（语义上仍是「最后写的人覆盖」，锁只防写坏）。

---

## 十个工具

| 工具 | 作用 |
|---|---|
| `memory_read(filename="FACT.md", tail=0, offset=0, limit=0)` | 读记忆文件；`tail=N` 读末尾 N 行（JOURNAL 最新在前，返回**最新 N 条**）；`offset`/`limit` 按行号读一段（读归档时最省 token）。可读 `FACT.md` / `FACT.detail.md` / `FACT.archive.md` / `JOURNAL.jsonl` / `JOURNAL.archive.jsonl` / `SOUL.md` / `USER.md` / `notes/<名称>.md` |
| `memory_update(content)` | 整篇覆盖 `FACT.md`；**写入前自动备份** + **缩水保护** |
| `memory_append(text, tags=[], merge=True)` | 往 `JOURNAL.jsonl` **最前面**写入一条事件（最新在前）；**默认「巩固」**：与今天某条相似度 ≥90% 就并进那条，不新增 |
| `memory_search(query="", limit=20, tag="", after="", before="", include_archive=True, include_notes=True, full=False, semantic=True)` | 检索：主 `JOURNAL.jsonl` + **JOURNAL 归档事件** + 归档文件（`*.archive.md`）+ **FACT 资料层** + `notes/*.md`；有 query 时**按相关度排序**（整句命中/多词覆盖 × 复现次数 + 轻度新近度 + tag + 取用反馈），有语义模型且关键词一条都没命中时用向量相似度兜底；`semantic=False` 关掉，默认每条只给**命中片段**（`full=True` 给整条原文）；支持 tag / 日期过滤（`YYYY-MM-DD`，本地日期）与 `include_archive=False`。每条命中带 `[id: …]` 可回调反馈 |
| `memory_recall(query="", limit=5, budget_chars=1800)` | **一步取回**：最相关的几条记忆原文（带 ID），按字符预算截断——开场 / 回答历史问题前先回忆用；要过滤、分页、片段就换 `memory_search` |
| `memory_archive_journal(keep=600)` | **条数归档**：把 `JOURNAL.jsonl` 最老的条目搬进 `JOURNAL.archive.jsonl`（默认保留最新 600 条）；搬之前两个文件都先备份，按 `(ts, text[:80])` 去重，重复调用不会重复归档 |
| `memory_stats()` | **记忆体检（只读）**：各文件体积/行数/条数、最后修改时间与距今天数、JOURNAL 首末时间与今日新增（到 600 条的 90% 会提醒）、备份占用、取用反馈摘要；超阈值给整理提示 |
| `memory_brain(style="neuron")` | **把记忆画成图**：`neuron`（默认）生成神经元网络图、`star` 生成星图，写到 `<MEMORY_DIR>/记忆脑图.html`（星图为 `记忆地图.html`）；单文件自包含，双击即看。见下面「可视化」一节 |
| `memory_digest(recent=10)` | **一页摘要**：FACT.md 的 `##` 目录（带行号）+ 最近 N 条 JOURNAL + `notes/` 列表；开场或上下文压缩后回顾用，比整篇注入省 token |
| `memory_feedback(verdict, id="", ids=None, note="", query="")` | **取用反馈**：回报 `memory_search` 命中的条目里哪些真被用上；`verdict` 只能是 `used` / `modified` / `unused`。只追加写 `feedback.jsonl`，不碰记忆正文；ID 按当前内容与位置校验，失效或无效时整批拒绝写入 |

给模型用的习惯：

| 想做的事 | 调用 |
|---|---|
| 读长期记忆 | `memory_read()` |
| 只读 FACT 末尾几节（省 token） | `memory_read(tail=50)` |
| 按行号读归档的一段（配合 search 给的行号） | `memory_read(filename="FACT.archive.md", offset=88, limit=12)` |
| 读资料层里某一类东西（路径清单、环境备忘） | `memory_read(filename="FACT.detail.md")` |
| 记一条事件（只写结论，不抄原文） | `memory_append(text="...", tags=["项目"])` |
| 手动补一条重复内容（不想合并） | `memory_append(text="...", merge=False)` |
| 找以前记过的事 | `memory_search(query="关键词")`（默认连归档一起搜） |
| 开场先回忆几条相关的事（不用自己翻） | `memory_recall(query="关键词")` |
| 找已经搬进归档的旧事 | 同上，不用额外参数；需要看原文就 `memory_read(filename="FACT.archive.md")` |
| 看某个方向最近都发生了什么 | `memory_search(tag="项目")` 或 `memory_search(after="2026-10-01", before="2026-10-31")` |
| 先看记忆整体状态、该不该整理 | `memory_stats()` |
| 想“看见”记忆长什么样 | `memory_brain()`，然后打开生成的 HTML |
| JOURNAL 条数接近上限、要瘦身 | `memory_archive_journal()`（默认留最新 600 条；**搬家不是删除**，归档照样能搜） |
| 重写整篇 FACT（谨慎） | `memory_update(content="...")` |
| 开场先看一页摘要（FACT 目录 + 最近事件 + notes） | `memory_digest(recent=10)` |
| 读手写笔记 | `memory_read(filename="notes/你写的笔记.md")` |
| 用完记忆后回报有没有用上 | `memory_feedback(verdict="used", id="<search 给的 id>")` |

---

## 记忆文件格式

目录结构（默认 `~/memory`，用环境变量 `MEMORY_DIR` 可改到任意位置）：

```
<MEMORY_DIR>\
├── FACT.md                 长期记忆：身份、项目、环境、约定……（整篇覆盖）
├── FACT.detail.md          资料层（可选）：查得到的事实/路径/清单，不进每轮注入，按需 memory_read
├── FACT.archive.md         归档（可选）：从 FACT 搬出的旧段落，不进固定注入，靠 memory_search 找回
├── JOURNAL.jsonl           事件日志：每行一条 JSON（只追加）
├── JOURNAL.archive.jsonl   归档事件（可选）：memory_archive_journal 搬出来的老条目，memory_search 照样搜得到
├── SOUL.md                 人格定义（只读）
├── USER.md                 用户档案（只读）
├── feedback.jsonl          取用反馈（可选）：memory_feedback 追加写的日志，不进注入、不影响搜索
├── .index/                 派生索引缓存（自动生成）：SQLite memory.db（+ WAL），可随时整个删掉重建；不进 git
├── .memory.lock            跨进程写锁文件（自动生成，空文件）；不进 git
├── notes/                  手写笔记（可选）：`memory_read(filename="notes/xxx.md")` 读，`memory_search` 默认也搜
```

`JOURNAL.jsonl` 每行格式（时间戳统一 **UTC、`Z` 结尾、毫秒**，方便跨机器合并排序）：

```json
{"ts":"2026-10-19T06:59:54.413Z","tags":["项目","进度"],"text":"一句话结论，不抄原文。"}
```

`templates/` 里有一份空的 FACT 骨架和 JOURNAL 示例，可以先照着抄。

**FACT 太大怎么办（归档）**：新会话往往得把 `FACT.md` 整篇读进来，所以它越短越好。用 `memory_stats()` 看体积，超过约 60 KB 就把「日期流水」这类旧段落**整节**剪到 `FACT.archive.md`（原文不动，FACT 原位留一行指针），并且**先备份**。归档文件不参与固定注入，但 `memory_read` 能读、`memory_search` 默认会搜——**归档 = 搬家，不是丢弃**。

同理，同一个方向的东西越攒越多、每次都要翻 FACT 才找得到时，就单独开一个 `FACT.detail.md` 放进**资料层**：里面按 `## 小节名` 分节，只在需要时 `memory_read("FACT.detail.md")` 或让 `memory_search` 命中节名。FACT 只留"我该怎么跟你说话"，查得到的事实和清单全搬进 detail。

**JOURNAL 顺序约定**：`JOURNAL.jsonl` 与 `JOURNAL.archive.jsonl` 都是**最新在前**（新事件插到最前，旧的在末尾；归档把更老的一批留在归档文件末尾）。

**JOURNAL 条数怎么办（归档事件）**：JOURNAL 的瓶颈不是文件大小（搜 450 KB 只要 6 ms），而是**每轮会话都要注入的索引**——一条约 120 字符 ≈ 75 token，600 条就是 4 万多 token。所以按条数管：`memory_stats()` 到 600 条的 90% 会提醒，调一次 `memory_archive_journal()` 把最老的搬进 `JOURNAL.archive.jsonl`（默认保留最新 600 条）。搬是**复制到归档再删主文件**，两个文件都先备份，按 `(ts, text[:80])` 去重；归档条目 `memory_search` 照样搜得到，并标注「（归档）」。

---

## 安全设计

1. 🔒 **缩水保护**：`memory_update` 若发现新内容不足 1KB、且旧内容是它的 **3 倍以上**，直接拒绝——防一次误写/截断毁掉全部记忆。真要整篇覆盖，请直接编辑文件（记得先备份）。
2. 💾 **自动备份**：每次覆盖写入前，旧文件先备份成 `FACT.md.bak-<时间戳>`。
3. 📖 **读取白名单**：`memory_read` 只能读 FACT / FACT.detail / FACT.archive / JOURNAL / JOURNAL.archive / SOUL / USER 以及 `notes/*.md`，`../../secret.txt` 这类越权路径会被拒。
4. 🏠 **数据不出本机**：服务器只读写本地文件，没有任何网络请求。
5. 🔧 **路径不写死**：`MEMORY_DIR` 环境变量，换机器只改一处。

---

## 项目结构

```
memory-mcp/
├── memplain/
│   ├── __init__.py            包入口（导出 main、__version__）
│   ├── __main__.py            支持 python -m memplain
│   ├── store.py               存储层：路径解析、原子写、备份、追加、notes/、跨进程写锁
│   ├── indexdb.py             派生索引（SQLite）：增量刷新、可删可重建、条目 ID 生成、切节
│   ├── index.py               检索/摘要：打分、片段、render_search、digest、recall、ID 校验
│   ├── semantic.py            可选语义检索层：bge-small-zh ONNX 嵌入 + 向量库 + 词法未命中时的语义兜底
│   ├── feedback.py            取用反馈：feedback.jsonl 加锁追加、容错读取、统计
│   ├── server.py              MCP 工具注册与参数校验（薄壳）
│   ├── brain.py               记忆脑图：神经元视图 → 自包含 HTML
│   ├── starmap.py             记忆星图：另一种布局
│   └── curve.py               记忆曲线 S → curve.json（脑图用它算标签亮度）
├── server.py                  兼容层：老配置里写 server.py 路径照样能跑
├── pyproject.toml             打包配置（`pip install memplain`）
├── requirements.txt           源码方式的依赖（只有 mcp）
├── _test.py                   本地自检：临时目录 + 完整握手 + 十个工具 + 越权断言
├── README.md / CHANGELOG.md / LICENSE
├── examples/                  三个客户端的接入配置示例
└── templates/                 记忆文件骨架
```

---

## 可视化：把记忆画成脑图

记忆是一堆纯文本，读起来没有形状。`memory_brain` 把它画成一张**神经元网络图**：

```
你在客户端里说一句：画一下我的记忆
→ memory_brain()
→ 已生成：<MEMORY_DIR>/记忆脑图.html（91.3 KB）
```

生成的是**单文件自包含 HTML**——CSS/JS 全内嵌，双击就开，不联网、不装依赖、不用起本地服务。拷给别人也能看。

图里有什么：

- **胞体** = `FACT.md` 的每个 `##` 小节，核心在中间，小节围着它长
- **突触簇** = `JOURNAL.jsonl` 的标签，按「同一条事件里一起出现」连成簇——一起出现越多，连线越粗
- **纤维** = 事件把它连过的标签串成线，脉冲沿着纤维传导，经过时点亮胞体
- **亮度** = 标签的亮度由**记忆曲线** `S = 权重 × exp(-天数/τ)` 决定：越久越淡，但**不会消失**——淡到最低仍留着形状

交互：拖动平移、滚轮缩放、悬停看提示、点击看那条记忆的原文、可以重播一次电位波。页面每 5 分钟自动重载（保留缩放和视角），记忆更新了不用手动刷。

`memory_brain(style="star")` 是同一份数据的星图布局，写到 `记忆地图.html`。

只想算曲线、不画图：

```bash
memplain-curve --write     # 写 curve.json，脑图会读它调亮度
```

三个生成器（`memplain/brain.py`、`memplain/starmap.py`、`memplain/curve.py`）**只用 Python 标准库**（`json` / `math` / `os` / `sys` / `pathlib` / `datetime`），不依赖 matplotlib，也不需要浏览器服务。装完包就带着，命令行入口是 `memplain-brain` / `memplain-starmap` / `memplain-curve`。

---

## 设计取舍：真源纯文本，索引只是派生缓存

- **可读**：出问题打开文件就能看，不用工具、不用查询语句
- **可迁移**：换机器拷一个目录就完事，没有导出/导入格式
- **可版本化**：`git diff` 能看见记忆是怎么长出来的
- **派生索引不破坏以上三条**：v0.9.0 的 `memory_search` 走 SQLite（`<MEMORY_DIR>/.index/memory.db`），
  但它只是纯文本的缓存——删掉 `.index/` 下次调用自动重建，校验/ID 仍按文本内容指纹算，不写任何东西进真源
- **锁定边界**：写路径走跨进程文件锁（`.memory.lock`），防的是并发写坏；语义上仍是「最后写的人覆盖」
- **缺点**：语义检索是**可选层**（默认不装依赖时不启用）；`FACT.md` 变大后要配合 `tail` 分页读，或先用 `memory_stats()` 看体积再决定是否整理

这些缺点是有意接受的——记忆量在"几千条事件、几十 KB 正文"这个量级时，关键词检索已经够用；
语义检索（v0.10.0）按「装了就用、没装照旧」做，保持纯文本 + 零强依赖两条底线。

---

## 常见问题

- **装了没反应？** 先确认 `MEMORY_DIR` 存在且可写；客户端里手动调用 `memory_read` 看返回。
- **Windows 路径怎么写？** JSON 里反斜杠要转义：`"D:\\memory"`；YAML 里用单引号：`'D:\memory'`。
- **换机器怎么办？** 拷整个记忆目录过去，只改 `MEMORY_DIR`，其他不动。
- **能和官方 memory MCP 一起用吗？** 能，它们各管各的目录；本项目的记忆是纯文本，随时能肉眼检查。
- **mcp 1.x 报错？** 升级：`pip install -U "mcp>=2.3.0"`。

---

## 版本

见 [CHANGELOG.md](CHANGELOG.md)。当前版本 **v0.10.3**（2026-12-22）：修了三个 bug（归档误去重、反馈 ID 跨行号失效、索引残留）；可选语义检索（bge-small-zh-v1.5 量化 ONNX，`memplain-embed` 下载/构建，词法优先 + 候选内语义重排 + 词法全空兜底，`semantic=False` 可关）；向量矩阵进程内缓存 + 线程数可配（`MEMPlAIN_EMB_THREADS`）。

## 许可

MIT，见 [LICENSE](LICENSE)。

## 致谢

基于 MCP 官方 Python SDK（[modelcontextprotocol/python-sdk](https://github.com/modelcontextprotocol/python-sdk)）实现；
接口设计参考了社区里常见的 `memory_read / memory_update / memory_append / memory_search` 四工具约定；`memory_stats` 是本项目额外加的只读"体检"口，不参与读写。
