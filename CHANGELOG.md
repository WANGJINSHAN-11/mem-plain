# 更新日志

## v0.10.3 — 2026-12-22

### 语义检索改成「候选内重排」（词法候选不增）
- 0.10.1 的混合打分把关键词命中组打崩（同模板高相似噪声把真答案顶下去）。
  这一版改为**只在词法已命中的候选内重排**：词法先取前 `max(limit*3, limit+10)` 条候选，
  用「词法分 + 0.5 × 余弦」重排，**不往结果里加新条目**（改的是排序，不是集合）。
- 权重 `SEM_RERANK_W` 默认 0.5（环境变量 `MEMPlAIN_RERANK_W` 可调）；候选只 embed 十几条，
  不碰全量向量表（`.index/vectors.db` 只留给「词法全空」的兜底）。
- 权重扫描（300k 条 / 144 题）：W=0 → first 56 / ok 136；0.3 → ok 139；
  **0.5 → first 58 / found 102 / ok 142**；1.0 → first 61 / ok 139；2.0 → first 62 / ok 137；5.0 → ok 130。
  选 0.5：唯一「提升且无组退步」（事后回顾 first 0→2、found 16→22、ok 16→22，其余组不变）。
- 词法一条都没命中时，仍走 0.10.2 的语义兜底路径；`semantic=False` 同时关掉重排和兜底。

## v0.10.2 — 2026-12-22

### 语义检索改成「词法优先、语义兜底」+ 提速
- 144 题 / 30 万条压测（0.10.1 全开语义）：first 56→30、ok 136→51、p50 336ms→8397ms。
  唯一正向是「事后回顾」first 0→6、ok 16→20；改用别名 ok 24→0。
- **混合打分 → 两段式**：先跑纯词法（排序与 0.9.1 一致）；只有词法**一条都没命中**时，
  才用向量相似度兜底（cosine ≥ 0.42，分数 = cosine × 10 + 轻度新旧 + 反馈）。
  词法有命中时不再给语义加分（同模板的高相似噪声会把真答案顶下去）。
- **线程**：`intra_op_num_threads` 从写死的 2 改为读 `MEMPlAIN_EMB_THREADS`（默认 min(8, 核数)）；
  实测 30 万条 embedding：2 线程 134 条/s → 16 线程 328 条/s。
- **向量矩阵进程内缓存**：按索引来源快照（文件 mtime/size）缓存 (ids, matrix)，记忆没变时
  查询不再重读 600MB 向量表；`.index/vectors.db` 仍是派生缓存。
- 结果尾注改为「关键词没命中，以上结果由向量相似度兜底选出」；`semantic=False` 仍可关。
- README / server.py 工具描述同步。

## v0.10.1 — 2026-12-22

### 修三个 bug（来自 12-18 的 0.9.1 复测报告）
- **归档误去重**：`memory_archive_journal` 原来用 `(ts, 正文前 80 字)` 判重，同时间戳、开头 80 字相同、结尾不同的两条记录会被当成重复丢掉（只留一条）。改成**整行内容的 SHA-256** 判重。
- **反馈 ID 失效**：条目 ID 从 `v1:<码>:<路径>:L<行号>:<指纹>` 改为 `v2:<码>:<路径>:<指纹>`，去掉行号。JOURNAL 最新在前，头部插一条后所有行号 +1，原来 10 个有效反馈 ID 会全部失效——现在 ID 只随内容变。
- **索引残留**：`refresh()` 把 `seen.add(rel)` 放在 `path.stat()` 之前，文件被删后 stat 失败直接 `continue`，旧索引行永远不删（同进程还能搜到）。改到 stat 成功之后，删掉的文件会正常从索引里消失。
- `_test.py` 增加三条回归用例（归档同前缀双胞胎、ID 跨行号稳定、删源文件后搜不到），全套断言通过。
- 兼容性：旧 `v1:` 反馈 ID 会失效（feedback.jsonl 里的旧记录保留但不再参与加权）；`SCHEMA_VERSION` 1 → 2，旧的 `.index/memory.db` 自动删表重建（向量库也会随新 ID 重建一次）。

## v0.10.0 — 2026-12-22

### 可选语义检索（向量）
- 新增 `memplain/semantic.py`：本地 `bge-small-zh-v1.5`（量化 ONNX，~24MB，512 维，CLS 池化 + L2 归一化）嵌入层。
  依赖全部可选（`pip install "memplain[semantic]"` → numpy + onnxruntime + tokenizers≥0.20,<1.0），
  没装 / 没下载模型时静默退回纯词法，行为与 v0.9.1 完全一致。
- 向量库是派生缓存：`<记忆目录>/.index/vectors.db`（SQLite，`entry_id` + 模型名 + 512 floats），
  按 `entry_id` 增量（只给新条目算），模型变了整表重建；删掉自动重建。
- `memory_search` / `memory_recall` 新增 `semantic: bool = True`：关键词命中时语义相似度做加分
  （余弦超过 0.30 的部分 × 5，最多 +2.5），关键词没命中时余弦 ≥ 0.42 才入选（分数 = 余弦 × 10）；
  结果末尾会标注「本次检索含语义匹配」。`semantic=False` 回到纯词法。
- 覆盖范围：JOURNAL / JOURNAL 归档事件 / 归档文件 / FACT 资料层 / notes（全部条目进同一向量库）。
- 新命令 `memplain-embed`：`download`（从 hf-mirror 拉模型到 `~/.memplain/models/bge-small-zh-v1.5/`，
  可用 `MEMPlAIN_MODEL_DIR` 换目录）、`build`（建/更新向量库）、`status`、`search`。
- 实测（2026-12-22，真实记忆库 893 条 / 32s 全量建库）：查「电脑频繁死机重启是什么毛病」——
  词法 0 命中，混合后前三条是 12-21 蓝屏 0xA / AMD 音频驱动相关的记录。
- 测试：`_test.py` 里「词法没命中」那条断言显式传 `semantic=False`；其余断言全过。
- 历史背景：这一版是用户 2026-12-22 定下的方向——不想继续按条数归档，靠「全量 JOURNAL + 按需向量召回」找旧事。

## v0.9.1 — 2026-12-17

### JOURNAL 约定改为「最新在前」
- `JOURNAL.jsonl` 与 `JOURNAL.archive.jsonl` 改成**最新条目在最前、旧的往后**（`memory_append` 用新增的 `store.prepend_lines` 原子插到最前面；归档把更老的那批留在文件末尾）。
- `memory_read(tail=N)`：JOURNAL 的 `tail` 现在返回**最新 N 条**（`lines[:N]`），其他文件语义不变。
- `memory_append` 的按天巩固扫描改从最前 500 行开始；`memory_stats` 的首末时间改为按 ts 取 min/max（不再依赖文件首尾行）；`memory_search` 空 query 取最新 limit 条；`memory_digest` 的最近条目取最前 N 条；`memory_brain` / `memory_map` 取最前 8 条。
- 兼容性：旧版「最旧在前」的文件仍能被正确检索（搜索按相关度/时间戳），但新写入会出现在最前；建议整份反转一次（脚本 `sync_memory.py` 已按 ts **降序**写回）。

## v0.9.0 — 2026-12-17

### 为什么：v0.8.0 是「拆层」，这一版是「从地基重做」
v0.8.0 把 store / index 拆开了，但每次搜索仍然整份重读 JSONL + 逐个段落扫描，写入也没防
多进程同时改（DSH 与 Cherry 同时写会互相覆盖）。这一版做了四件事，工具名与返回语义保持兼容：

### 新文件：`memplain/indexdb.py` —— 派生索引（SQLite）
- `<记忆目录>/.index/memory.db` 是由纯文本文件**派生**出来的缓存，真源不变、文件可随时删掉重建。
- `sources` 表记每个文件的 `(mtime_ns, size)`，只重解析**变过的**文件（增量刷新）。
- 三类行：`events`（JOURNAL / JOURNAL.archive.jsonl）、`sections`（FACT.detail.md 按 `## ` 切节）、
  `lines`（`*.archive.md` 与 `notes/*.md` 逐行）。所有行的 `entry_id` 都由内容指纹算出（确定性）。
- `PRAGMA busy_timeout=15000` + WAL；`schema_version` 记在 `kv` 表，结构变更时自动删表重建。
- `.index/`、`.memory.lock` 要写进记忆仓库的 `.gitignore`（不进 Gitee）。

### `memplain/store.py` —— 跨进程写锁
- 新增 `MemoryStore.locked()`：同线程可重入的 contextmanager（进程内 RLock + 跨进程文件锁，
  Windows `msvcrt.locking` / POSIX `fcntl.flock`，锁文件 `.memory.lock`）。
- `write_text` / `append_lines` 自动加锁；`memory_update`、`memory_append`、`memory_archive_journal`
  包住整段「读-改-写」，不再有并发覆盖窗口。

### `memplain/index.py` —— 检索走索引 + 相关度打分 + 片段
- `search()` 的数据全部来自 `indexdb`，不再逐次重读文件；参数与旧版兼容，新增 `full=False`
  （默认返回命中片段，`full=True` 才给整条原文）。
- 有 query 时按相关度排序：整句命中 / 多词覆盖 × 复现次数 + 轻度新近度加权（180 天半衰）
  + tag 命中加分 + `feedback.jsonl` 里 used/modified 加分；空 query 保持按时间取最近。
- `memory_search` 结果每条仍带 `[id: v…]`；`validate_entry_ids` 改用索引的 `valid_ids()`。
- `digest()` 的 JOURNAL 最近条目改从索引取；`notes/` 列表与 FACT 目录照旧。
- `_merge_into_today` 仍保留原语义（同一线程内嵌套 `locked()` 可重入）；`append` 的条数计数
  用 `journal_count()`（索引 COUNT）。

### 新工具（第十个）：`memory_recall(query="", limit=5, budget_chars=1800)`
- 一步取回最相关的几条记忆原文（带 ID），按字符预算截断 —— 开场 / 回答历史问题前先回忆用，
  比 `memory_search` 省调用；要过滤、分页、片段就换 `memory_search`。

### 测试与实测
- `_test.py`：工具清单加 `memory_recall`；全部断言通过（含 feedback 校验、归档、notes、digest）。
- 锁测试：4 个进程各 20 次「读-改-写」计数器，结果正好 80；同线程嵌套 `locked()` 正常。
- 真实记忆目录实测（v0.9.0 索引）：第一次搜索 111 ms（建索引），第二次 14 ms；digest 12 ms。
- 进程内缓存（2026-12-17 补）：索引对象把 all_events / all_lines / all_sections 缓存在内存里，
  事件带预热小写副本 `low`/`tagl`，`_recency_bonus` 走 lru_cache，片段只给最终 `limit` 条做；
  源文件不变时 refresh 只 stat 不查表。实测 `query="记忆"` 中位 **4.1 ms**（缓存前 54.7 ms，
  v0.8.0 旧实现 33.3 ms），空查询 3.3 ms（旧 35.2 ms）；输出仍是 11889 / 9258 字符。
  缓存只对**本进程自己的** DB 写入乐观失效，别的进程刷新过 DB（sources 快照变了）会自动清空重载。

### 下面这段（原名「未发布」）是 v0.8.0 之后的取用反馈改动，一并随 0.9.0 发布

### 为什么
搜索（`memory_search`）是知识工程的前三环：采集 → 组织 → 检索。缺的第四环是**取用反馈**——
调用方用完一条记忆后，没有任何途径告诉系统"这条用上了 / 改了再用 / 没用上"。
这一版补上闭环，同时给每条检索结果一个**可校验的稳定 ID**。

### 新增：`memory_feedback(verdict, id="", ids=None, note="", query="")`
- `verdict` 只能是 `used`（用了）/ `modified`（改了再用）/ `unused`（没用上）。
- 只追加写 `<记忆目录>/feedback.jsonl`，不碰任何记忆正文、不进注入；同一条目可多次评价
  （追加日志，不覆盖）。**v0.9.0 起** feedback 进入检索打分加权：used/modified 加分（每条上限
  +3.0），unused 轻扣（-0.065）。
- ID 按**当前内容与位置**校验（`v1:<码>:<相对路径>:L<行号>:<内容 SHA-256 前 16 位>`）；
  内容或行号变了 ID 就失效；整批里只要有一个无效就**一条都不写**。
- 同批重复的 ID 只记一次。

### `memory_search` 返回 ID
- 每类命中行尾带 `[id: …]`（JOURNAL / 归档事件 / `*.archive.md` / FACT.detail 节 / notes 行），
  可直接拿来回调 `memory_feedback`。

### `memory_stats`
- 追加一行取用反馈摘要：总条数、used / modified / unused 计数、最近一次反馈时间。

### 新文件 / 改动
- 新增 **`memplain/feedback.py`**：反馈日志的构建、跨进程加锁追加（Windows `msvcrt` / POSIX `fcntl`）、
  容错读取、统计。纯标准库。
- `memplain/index.py`：新增 ID 生成（`make_entry_id` / `_journal_event_id`）、`_collect_valid_ids`、
  `validate_entry_ids`、`_detail_sections`；数据类补充 `line` / `id` 字段；`render_search` 输出 ID 与提示。
- `memplain/server.py`：注册 `memory_feedback`；`memory_stats` 加反馈摘要；`memory_search` 描述提 ID。
- `_test.py`：工具清单断言加 `memory_feedback`；新增 ID 生成、反馈写入、非法输入拒绝、
  批量去重、失效 ID 拒绝、反馈不污染搜索的断言。
- README：工具表第八 → 第九个工具，补 `memory_feedback` 用法与 `feedback.jsonl` 说明。

## v0.8.0 — 2026-12-15

### 为什么
v0.7.0 之前，读、写、搜、归档、体检、画图全挤在 `server.py` 一个文件里（约 540 行），
每次加功能都要在同一个文件里改多处；`notes/`（手写笔记）也没进读取白名单和搜索范围。
这一版做的是**底层重构**：把存储和检索拆出去，工具名和文件格式保持不变。

### 新文件
- **`memplain/store.py`**（存储层）：`MemoryStore` 封装路径解析、读取、原子写、备份、追加。
  - `READABLE` 白名单 = FACT / FACT.detail / FACT.archive / JOURNAL / JOURNAL.archive / SOUL / USER，**加上 `notes/*.md`**；
    `notes/../FACT.md` 这类越权路径被拒。
  - 写入走临时文件 + `os.replace`（原子写），覆盖前自动 `.bak-<时间戳>`。
  - `append_lines` 在末尾缺换行时先补 — 修掉「两条 JSON 粘成一行」的可能。
- **`memplain/index.py`**（检索/摘要层）：`search()`（JOURNAL + 归档事件 + `*.archive.md` + FACT.detail 按节 + `notes/*.md`）、
  `render_search()`、`digest()`。`include_archive` 现在同时管归档事件与归档文件（旧版只有前者受控）。
- **`memplain/server.py`**：从 540 行减到薄壳，只管 MCP 工具注册与参数校验。

### 新工具（第八个）
- **`memory_digest(recent=10)`**：开场 / 压缩后的一页回顾——FACT.md 的 `##` 目录（带行号）、
  最近 N 条 JOURNAL、`notes/` 列表。比整篇注入省 token。
- `memory_read` 可读 `notes/<名称>.md`；`memory_search` 新增 `include_notes=True`，命中会单独列「notes 命中」。

### _test.py
- 工具清单断言加 `memory_digest`。
- 新增：notes 读写/搜索/越权、`memory_digest` 内容、JOURNAL 末尾缺换行时 append 不产生坏行。

### 文档
- README：工具表补 `memory_digest`、`notes/` 目录说明、项目结构（store.py / index.py）。
- 版本号 0.7.0 → 0.8.0。

## v0.7.0 — 2026-11-01

### 为什么
记忆的瓶颈不是文件大小（搜 450 KB 只要 6 ms），而是**每轮会话都要注入的索引**：
一条事件约 120 字符 ≈ 75 token，600 条约 4.5 万 token；FACT 里如果塞满"查得到的事实"，读一遍也一样贵。
所以这一版做两件事：把 JOURNAL 的**条数**当成硬指标来管，把 FACT 里"只在需要时才用"的**资料**挪出去。

### server.py
- 新增 **`memory_archive_journal(keep=600)`**：把 JOURNAL 里最老的条目搬进 `JOURNAL.archive.jsonl`（默认保留最新 600 条）。
  搬之前两个文件都先备份；按 `(ts, text[:80])` 去重，重复调用不会重复归档。
- `JOURNAL_LIMIT = 600`；`memory_stats` 到 90% 提醒、超限给出明确提示（"调 `memory_archive_journal` 即可"）。
- `memory_search` 现在**也搜归档事件**：`JOURNAL.archive.jsonl` 按 JSON 解析，query / tag / 日期过滤规则与 JOURNAL 完全一致，结果标注「（归档）」。
- 新增 **`FACT.detail.md` 资料层**：查得到的事实 / 路径 / 清单放这里，按 `## 小节名` 分节，不进每轮注入。
  `memory_read` 可直读；`memory_search` 命中小节时给出节名 + 首条命中行。
- `READABLE` 增加 `FACT.detail.md` 与 `JOURNAL.archive.jsonl`。
- `memory_stats` 把归档文件单独列一行（体积、条数、时间跨度）。
- 默认记忆目录从写死的 `E:\memory` 改成 `~/memory`；`MEMORY_DIR` 环境变量仍然优先。

### _test.py
- 工具清单断言加 `memory_archive_journal`（现在是六个工具）。

### 文档
- README：工具表补 `memory_archive_journal` 和两个新文件；新增「FACT.detail 资料层」「JOURNAL 条数怎么办」两段；示例路径去掉写死的盘符。
- 版本号 0.6.1 → 0.7.0。

### 新增：记忆脑图（内置，不是外挂脚本）
- **`memory_brain(style="neuron")`** —— 第七个 MCP 工具，直接把记忆目录画成图：
  `neuron`（默认）＝神经元网络视图，`star` ＝星图视图；写到 `<MEMORY_DIR>/记忆脑图.html`（星图为 `记忆地图.html`）。
- **`memplain/brain.py`**：FACT 的每个 `##` 小节是胞体，JOURNAL 标签按「同条事件共现」连成突触簇，
  事件把标签串成纤维，脉冲沿纤维传导并点亮胞体；生成**单文件自包含 HTML**，双击即看。
- **`memplain/starmap.py`**：同一份数据的星图布局。
- **`memplain/curve.py`**：记忆曲线 `S = 权重(tag) × exp(-Δ天/τ)`（τ = 45 天日常 / 180 天重要），
  写 `curve.json`；脑图读它给标签算亮度——**衰减的终点是一句话，不是消失**。
- 三个模块只用标准库（`json`/`math`/`os`/`sys`/`pathlib`/`datetime`），随包安装即可用；
  也提供命令行入口 `memplain-brain` / `memplain-starmap` / `memplain-curve`。
- 统一读 `MEMORY_DIR` 环境变量（不设就是 `~/memory`），与 `server.py` 一致。

### README
- 新增「可视化：把记忆画成脑图」一节；工具表 6 → 7 个；项目结构补三个新模块。


## v0.6.0 — 2026-10-24

### server.py
- **`memory_read` 支持按行号读一段**：新增 `offset`（从 1 起）与 `limit`（最多几行）。
  配合 `memory_search` 返回的 `[文件名:行号]`，可以直接取归档里的那几行，不用整份读（27 KB 的归档只读 10 行 = 省掉九成 token）。
- `tail` / `offset+limit` 两种取法都会在开头标出 `[文件 第 X–Y 行 / 共 N 行]`，方便确认读的是哪一段。
- `offset` 超出总行数时返回明确提示，不静默给空串。

### _test.py
- 新增断言：按行号读归档能命中目标行并带行号头；越界 offset 返回「超出范围」。

## v0.5.0 — 2026-10-24

### server.py
- **归档文件支持**：`memory_read` 白名单新增 `FACT.archive.md`。归档 = 从 `FACT.md` 整节搬出去的旧段落（如日期流水），**不进每次会话的固定注入**，但仍旧可读。
- **`memory_search` 默认搜归档**：新增 `include_archive=True`。结果分两段——JOURNAL 事件（带时间戳 / tags）与归档命中（带 `文件名:行号`）。默认开启，避免"图省事只搜 JOURNAL"把归档变成只进不出的黑洞。
- 新增内部函数 `_archive_files()`：记忆目录下所有 `*.archive.md` 都可搜，支持多个归档文件。
- `memory_stats()` 也报告归档文件的体积 / 行数 / 修改时间。

### _test.py
- 新增断言：归档文件可读、`memory_search` 默认能搜到归档内容、`memory_stats` 输出里含 `FACT.archive.md`

### 文档
- README：目录结构、读取白名单、工具表、习惯表补上归档说明；新增「FACT 太大怎么办（归档）」一节
- 版本号 0.4.0 → 0.5.0

## v0.4.0 — 2026-10-24

### server.py
- **`memory_search` 支持情境线索召回**：新增 `tag`（多个用逗号分隔，任一命中）、`after` / `before`（`YYYY-MM-DD`，本地日期，含当天）三个参数；`query` 改为可选，留空即"只按 tag/日期列出事件"。返回结果带上该条的 tags。
- **`memory_append` 支持「巩固」**：新增 `merge=True` 参数。写入前回看最近 500 行、只看今天，用 `difflib` 比对归一化文本；相似度 ≥90%（或新内容被旧条目包含）时不新增条目，而是把新信息用「；」并进那条、tags 取并集，并原子重写 JOURNAL（先自动备份）。`merge=False` 可强制新增。
- 新增内部工具：`_norm()`（归一化比对）、`_day_of()`（UTC 时间戳→本地日期）、`_parse_day()`、`_merge_into_today()`；常量 `MERGE_SIMILARITY = 0.90`。
- 原有四个工具的参数保持向后兼容（`memory_search` 的 `query` 仍是第一个参数）。

### _test.py
- 新增断言：重复追加必须走合并而非新增、tag 过滤、日期过滤（今天查得到/明天起查不到）

### 文档
- README：工具表与用法示例补上 `tag` / `after` / `before` / `merge`
- 版本号 0.3.0 → 0.4.0

## v0.3.0 — 2026-10-24

### server.py
- 新增第五个工具 **`memory_stats()`（只读"记忆体检"）**：返回 FACT / USER / SOUL / JOURNAL 的体积、行数/条数、最后修改时间与距今天数；JOURNAL 的首末时间与今日新增条数；备份文件个数与总占用；超阈值（FACT > 60 KB、JOURNAL > 400 KB）给整理提示。
- 设计取舍：**不做**搜索命中记账、**不做**自动归档。命中数据反映的是"谁搜过什么"，不等于记忆价值，且会多一个含 query 原文的敏感日志文件；归档是破坏性操作，留给人工判断。

### _test.py
- 工具清单断言改为五个，新增 `memory_stats` 断言（输出里必须含 `FACT.md` 与 `JOURNAL.jsonl`）

### 文档
- README：工具表与"给模型用的习惯"补上 `memory_stats`；自检说明改五个工具；"缺点"一节指向 `memory_stats`
- 版本号 0.2.0 → 0.3.0

## v0.2.0 — 2026-10-19

### server.py
- 升级到 **mcp 2.x 的 `McpServer` 接口**（`from mcp.server.mcpserver import MCPServer`），要求 `mcp >= 2.3.0`
- JOURNAL 时间戳统一为 **UTC、`Z` 结尾、毫秒**（`2026-10-19T06:59:54.413Z`），多端合并排序不会错位
- 缩水闸门拒绝文案去掉不存在的 `FORCE` 提示（原来会让模型以为有个开关）
- `memory_append` 统计条数改用 `with` 上下文，修掉一次文件句柄泄漏
- 启动时记忆目录不存在：提示后会**自动创建空目录**（原来是直接报错，append 时才炸）

### _test.py
- 改为**在临时目录里跑**：不再碰真实记忆（旧版会往真 FACT/JOURNAL 里写东西）
- 补齐四个工具的断言 + 越权读取断言（旧版只测了 3 个）
- 修 Windows 控制台 GBK 编码问题：记忆里有 emoji 时旧版会直接 `UnicodeEncodeError` 崩溃

### 打包与分发
- 新增 `pyproject.toml`（hatchling）：**打包配置先留着，暂未发布 PyPI**；README 与 examples 里不提供 `uvx` 装法，统一走源码方式
- 代码移入 `plaintext_memory_mcp/` 包，新增 `python -m plaintext_memory_mcp` 入口与 `plaintext-memory-mcp` 命令
- 根目录 `server.py` 改为**兼容层**：老配置里 args 指向 `server.py` 的照旧能跑（行为不变，自检已过）

### 文档
- README 首屏重构：30 秒看懂 → 克隆安装步骤 → 客户端三要素 → 常见问题
- 新增 `examples/README.md`（三个客户端的路径填法对照）
- README 重写：记忆文件格式、三个客户端的接入示例、安全设计、设计取舍
- 新增 `examples/`（Cherry Studio / DeepSeek Harness / Claude Desktop）、`templates/`（FACT 骨架、JOURNAL 示例）
- 新增 `LICENSE`（MIT）与本文件
- `.gitignore` 补上 `*.zip`、`/dist/`、`.DS_Store`

## v0.1.0 — 2026-10-13

- 首个版本：`server.py`（4 个工具 + 缩水闸门 + 自动备份 + 读取白名单）、`_test.py`、`requirements.txt`、`.gitignore`、README
