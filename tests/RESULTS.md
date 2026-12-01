# tests/RESULTS.md — 真跑输出

日期：**2026-12-01** ｜ 环境：Windows 11 + Python 3.11.4 + Node v24.15.0
（WSL 侧 Python 3.10 交叉验证过 core 语法，未在本文件记录）

本文件只贴**实际执行**的 stdout，不是手写期望值。命令都可以原样重跑。

---

## 0. 一条命令跑全部

```
$ python tests/run_all.py
...
========================================================================
汇总
========================================================================
  [PASS] core 行为测试（窗口/解析/归档/锁/契约/一致性向量）
  [PASS] Hermes 适配器（py_compile + fake ctx + 合成 state.db）
  [PASS] node --check index.js
  [PASS] node --check lib/digest-run.js
  [PASS] node --check lib/dsh-sessions.js
  [PASS] node --check lib/zstd-frames.js
  [PASS] node --check lib/core-bridge.js
  [PASS] node --check lib/llm.js
  [PASS] node --check lib/config.js
  [PASS] node --check bin/digest-once.mjs
  [PASS] DSH 适配器测试（node --test）
$ echo $?   # → 0
```

---

## 1. core 行为测试（Python，无第三方依赖）

```
$ python tests/run_core_tests.py
...
Ran 46 tests in 0.476s

OK

============================================================
ran=46 failures=0 errors=0 skipped=0
============================================================
```

覆盖的类：

| 测试类 | 断言什么 |
|---|---|
| `TestSelectSessions` | 窗口裁剪、`exclude_chat_ids`、`max_sessions`、每会话取尾 N 条再翻时间正序、单字符消息丢弃 |
| `TestContractValidation` | transcript v 不符 / `session_count` 不符 / 缺字段 / `last_at` 非数值 → 硬拒 |
| `TestParse` | 围栏 JSON、前置解释文字、尾逗号、纯垃圾、按句读截断 |
| `TestNormalize` | 100/30/10/40/90 各上限、非 dict 会话条目丢弃、`validate` 抓越界 |
| `TestArchive` | 先归档顺序、完全相同去重、相似度去重、history 关闭、分天归档迁移（含幂等）、按天裁剪 |
| `TestPipeline` | happy path 落盘、空窗口保旧快照、LLM 失败不落盘、二次重试恢复、disabled、坏 transcript、**归档失败不覆盖快照** |
| `TestLockAndDebounce` | 常驻锁、`last-run` 去抖、`claim` 命中 `debounced`、run_guard 互斥 |
| `TestRender` | `view` 缺文件文案、快照全文、`history`、help 文案 |
| `TestConformanceVectors` | 读 `tests/conformance/consistency-vector.json` 逐条命中 |
| `TestSchemaAgainstContract` | `digest.schema.json` 的属性集与 `normalize` 输出**一一对应**（防止文档与代码漂移） | 
| `TestPromptIsStable` | 消息角色、payload 字段集、标题 40 截断 |
| `TestCli` | `prepare` 子命令能跑通 |

其中约束"文档 ↔ 代码一致"的两条最值得看：

```python
props = set(schema["properties"])
data  = normalize.normalize({"summary": "x"}, 0, {"window_hours": 6}, "timer")
self.assertEqual(props, set(data), "digest.schema.json 的属性必须与 normalize 输出一致")
```

---

## 2. Hermes 适配器（Python）

```
$ python tests/test_hermes_adapter.py
test_collect_output_passes_core_contract ... ok
test_contract_shape_and_filters ... ok
test_missing_db_is_empty_not_crash ... ok
test_only_user_messages_and_order ... ok
test_per_session_limit_takes_tail ... ok
test_window_zero_returns_empty ... ok
test_help ... ok
test_now_without_ctx ... ok
test_unknown_subcommand ... ok
test_view_missing_file ... ok
test_py_compile ... ok
test_yaml_declares_hook ... ok
test_on_session_end_never_raises ... ok
test_register_wires_hook_and_command ... ok

----------------------------------------------------------------------
Ran 14 tests in 0.742s

OK

============================================================
ran=14 failures=0 errors=0
============================================================
```

`TestCollect` 用**合成的 `state.db`**（与真实 schema 同列名）验证只读 SQL：
`hidden=1`、`source='cron'`、窗口外、排除名单、无消息的会话都被正确排除；
`assistant` 消息不参与；单字符消息被 `length(trim(content))>1` 过滤。

---

## 3. DSH 适配器（Node）

### 3.1 语法检查

```
$ cd adapters/dsh && node --check index.js && node --check lib/digest-run.js \
    && node --check lib/dsh-sessions.js && node --check lib/zstd-frames.js \
    && node --check lib/core-bridge.js && node --check lib/llm.js \
    && node --check lib/config.js && node --check bin/digest-once.mjs
$ echo $?   # → 0（无输出即通过）
```

### 3.2 `node --test`（fake ctx + **真实 core CLI**）

```
$ cd adapters/dsh && node --test test/fake-ctx.test.mjs
[session-digest] mounted home=<TEMP>\dsh-home-xxxx sessions=D:\dsh\sessions python=python trigger=off
✔ zstd 多帧拆分与逐帧解压 (3.3041ms)
✔ parseEvents 抽取用户文本与标题（只认 user/message 的 text block） (1.013ms)
✔ readTranscript 产出 transcript 契约：排除 subagent 与窗口外会话 (33.8219ms)
✔ resolveSelection：配置优先 → 宿主默认 → 都没有则 fail-closed (1.1242ms)
✔ toGenerateOptions 把 system 拆到 options.system，用户消息用 text block (0.4007ms)
✔ streamText 拼接 text-delta；error 终态抛错 (0.6111ms)
✔ 端到端：fake ctx + 真实 core CLI 落盘，产出与 Python 侧同一份 digest (2126.5666ms)
✔ 端到端：第二次跑被 core 去重掉，归档不增长 (4215.803ms)
✔ 端到端：debounce 窗口内第二次直接跳过，不调 LLM (3374.1402ms)
✔ 空会话存储：no-sessions，不写快照 (1203.3959ms)
✔ LLM 失败：不写快照，且不抛异常到调用方 (1196.6981ms)
✔ 首次输出不是 JSON → 用 retry_messages 再跑一次并成功 (3328.1815ms)
✔ apply() 注册 /session-digest 命令，view 文案与 Hermes 一致 (1098.3294ms)
✔ core-bridge 解析路径与 python 命令 (0.6743ms)
ℹ tests 14
ℹ suites 0
ℹ pass 14
ℹ fail 0
ℹ cancelled 0
ℹ skipped 0
ℹ todo 0
ℹ duration_ms 16776.3528
```

注意第 7 条：**端到端测试用的是真实 core CLI**（子进程 `python core/bin/digest_cli.py`），
不是 JS 侧替身。它把产出与 Python 侧 `tests/fixtures/expected_digest.json` 逐字段比对——
这就是"两端同一份摘要"的可执行证据。

---

## 4. CLI 三段式演示（两端实际走的路）

```
$ python tests/demo_cli.py
### 1) prepare（DSH 适配器这样拿请求计划）
$ python core/bin/digest_cli.py --home <tmp> prepare --transcript transcript.json --reason cron --claim-gap-minutes 5
exit=0  ok=True  session_count=2  messages=2  retry_messages=3
  system 首行: 你在为一个私人助手写「他最近在忙什么」的一句话摘要，供陪伴型 AI 使用。
  user 载荷首 60 字: [{"title": "双端插件改造", "chat_type": "dm", "texts": ["把 session...

### 2) 第二次 prepare：去抖命中（不花 LLM 调用）
$ 同上  →  exit=1  {"ok": false, "reason": "debounced"}

### 3) finish（模型原始输出 → 归档 + 快照）
$ python core/bin/digest_cli.py --home <tmp> finish --plan plan.json --raw -   (stdin=带 ```json 围栏的输出)
exit=0  ok=True  v=2  reason=cron  session_count=2
  summary: 他在把 session-digest 插件拆成宿主无关内核加两个适配器，同时盯着 STM32 小车的电调参数。
  projects: ['session-digest', 'STM32 小车', 'DSH']  mood=忙碌
  sessions: [{"chat_type": "dm", "title": "双端插件改造", "gist": "拆分 core 与适配器"}, {"chat_type": "group", "title": "STM32 小车", "gist": "调参与等打印件"}]

### 4) view（只读渲染，两端口径一致）
$ python core/bin/digest_cli.py --home <tmp> view
📄 当前摘要 · 更新于 2026-12-01 20:47:04
窗口 6h ｜ 会话 2 ｜ 触发 cron

摘要：他在把 session-digest 插件拆成宿主无关内核加两个适配器，同时盯着 STM32 小车的电调参数。
项目：session-digest、STM32 小车、DSH
状态：忙碌

会话明细：
1. [dm] 双端插件改造
   拆分 core 与适配器
2. [group] STM32 小车
   调参与等打印件

### 5) history（append-only 归档）
$ python core/bin/digest_cli.py --home <tmp> history 10
🗂 历史摘要 1 条（最近 1 条）
· 2026-12-01 20:47:04 ｜ 2 会话 ｜ 他在把 session-digest 插件拆成宿主无关内核加两个适配器，同时盯着 STM32 小车的电调参数。

### 6) 落盘文件
  logs/digest.log  (118 B)
  plan.json  (3085 B)
  state/archive.jsonl  (495 B)
  state/digest.json  (571 B)
  state/last-run  (17 B)
  state/run.lock  (0 B)
  transcript.json  (1114 B)
```

"带 ```json 围栏的输出"能直接喂进去，说明宽松解析在 CLI 路径上也生效（不是只在单测里）。

---

## 5. 独立安装验收（干净 clone 跑全套）

开源硬指标「单独安装可用」的可执行版本：从本仓库 clone 到临时目录后重跑全部测试，
不依赖任何未入库文件、不依赖本机 profile。

```
$ git clone D:\proj\session-digest %TEMP%\sd-clone-1886013573
$ cd %TEMP%\sd-clone-1886013573 && python tests/run_all.py
...
========================================================================
汇总
========================================================================
  [PASS] core 行为测试（窗口/解析/归档/锁/契约/一致性向量）
  [PASS] Hermes 适配器（py_compile + fake ctx + 合成 state.db）
  [PASS] node --check index.js
  [PASS] node --check lib/digest-run.js
  [PASS] node --check lib/dsh-sessions.js
  [PASS] node --check lib/zstd-frames.js
  [PASS] node --check lib/core-bridge.js
  [PASS] node --check lib/llm.js
  [PASS] node --check lib/config.js
  [PASS] node --check bin/digest-once.mjs
  [PASS] DSH 适配器测试（node --test）
$ echo $?                # → 0
$ git ls-files | wc -l   # → 49
```

clone 出来只有 49 个文件，没有 `state/`、`logs/`、`config.json`、缓存或本地临时脚本
（`.gitignore` 与 `.gitattributes` 都生效）。

---

## 6. DSH 存储格式取证（只读，跑在真实安装上）

格式结论的可复现证据，脚本见 [`tools/probe-dsh-session.mjs`](../tools/probe-dsh-session.mjs)。

```
$ node tools/probe-dsh-session.mjs
node            : v24.15.0
builtin zstd    : true
sessions root   : D:\dsh\sessions
session files   : 59
sample file     : D:\dsh\sessions\<cwd-slug>\<session-id>\session.v4.jsonl.zstd
compressed bytes: 10002692
zstd frames     : 5601 (single-shot decode would yield 195 bytes only)
decoded bytes   : 31629002
event lines     : 9957

--- event type -> count ---
 1253 session-log-deepseek/delivery-accepted
 1249 step/start
 1249 assistant/message
 1249 step/end
 1036 tool/result
 1030 tool/call
  652 job/registered
  652 job/settled
  492 user/message
  482 agent/inbox/spliced
  232 turn/start
  232 turn/end
   69 workspace/changes
   15 request/header
   14 deliverables/presented
    8 session/end-seed
    ...
    1 session
    1 command/run

--- parseEvents() ---
header   : {"type":"session","version":4,"id":"<session-id>","createdAt":<ms>,"cwd":"D:\\<cwd>"}
title    : "<真实标题，不入库>"
userTexts: 491 first = "<真实内容，不打印>"
lastTime : <ms epoch> (ms epoch)
```

**关键数据点**：同一个文件单次 `zstdDecompressSync` 只能解出 **195 字节**（第一帧），
而真正的内容是 **31.6 MB / 9957 个事件**。这就是为什么必须做多帧切分——这也是
[`adapters/dsh/lib/zstd-frames.js`](../adapters/dsh/lib/zstd-frames.js) 存在的唯一原因。

### 6.1 真实数据上跑一次只读归一化（含耗时）

```
$ node tools/probe-real-sessions.mjs --window 6
root            : D:\dsh\sessions
windowHours     : 6
includeSubagents: false
elapsed ms      : 979
sessions        : 3
warnings        : 0
  session-<id>  texts= 18 age=    0min title="<真实标题不打印>"
  session-<id>  texts=154 age=  117min title="<真实标题不打印>"
  session-<id>  texts= 45 age=  293min title="<真实标题不打印>"
total user texts: 217

$ node tools/probe-real-sessions.mjs --window 72
elapsed ms      : 2347
sessions        : 10
warnings        : 0
total user texts: 912
```

6 小时窗口 ≈ **1 秒**、72 小时窗口 ≈ **2.3 秒**（含 59 个会话目录的 mtime 粗筛）。
单次摘要多花 1~2 秒换一次 LLM 调用，可接受；这也是 `max_messages_per_session`
默认 12 的原因——单个会话可能有 400+ 条用户消息。

---

## 7. 没跑过的（别当成通过）

| 项 | 状态 | 原因 |
|---|---|---|
| DSH 宿主内真实 `ctx.llm.stream` 调用 | **未验证** | 本轮禁止安装到 live profile；契约由 `cordis_inspect` 实测，调用由 fake ctx 测 |
| DSH bundle 安装到 live profile | **未验证** | 同上 |
| Hermes 软链安装 + 网关重启 | **未验证** | 禁止改 live 插件 |
| 外部 OpenAI 兼容端点真实请求 | **未验证** | `llm_external.VERIFIED = False`，只有 fake transport |
| `on_session_end` 600s 去抖标定 | **沿用原值** | 原插件经验值，未重测 |

详见 [`docs/ADAPTERS.md`](../docs/ADAPTERS.md) §6.2。
