# ADAPTERS.md — 能力矩阵、安装、降级、回滚

本文件是双端改造规范 §6「适配器接口契约」的逐项回答。代码在哪、行为如何、
缺什么能力、出事怎么退，全在这里。

实测基线：**2026-12-01**，Hermes（`<HERMES_HOME>/profiles/<profile>`）+ DSH desktop
（`app.asar` 打包版，Electron 内 Node 24 线）。

---

## 1. 能力矩阵

| 能力 | 共享层（core） | Hermes 适配器 | DSH 适配器 | 缺失时降级 |
|---|---|---|---|---|
| 会话来源 | 契约 `contracts/transcript.schema.json` v1 | 只读 `state.db`（`mode=ro`）SQL | 只读 `session.vN.jsonl.zstd`（多帧 zstd） | 读不到 → `no-sessions`，不写快照 |
| 窗口 / 排除 / 条数 | **唯一实现**：`transcript.select_sessions` | 把 `cfg` 传给 SQL 的 `LIMIT` | 传 `windowHours` 做文件 mtime 粗筛 | — |
| 提示词 | **唯一实现**：`prompt.PROMPT` | 原样发送 | 原样发送（system 单独放 `options.system`） | — |
| LLM 调用 | 只定义 `summarize(messages, attempt)->str` 协议 | `ctx.llm.complete` | `ctx.llm.stream`（text-delta 拼接到 finish） | `llm-failed` / `error`，不写快照 |
| provider/model 选择 | — | 宿主 `ctx.llm` 自己决定 | 配置 `provider`+`model` → 否则 `ctx.get('agentDefaultModel').currentSelection()` | 两处都没有 → fail-closed 抛错 |
| 宽松 JSON 解析 / 截断 | **唯一实现**：`parse.parse_json_loose` / `parse.clip` | 走 core | 走 core（**不在 JS 里解析**） | 重试一次后 `llm-failed` |
| 归档 / 去重 / 裁剪 | **唯一实现**：`archive.*` | 走 core | 走 core（经 CLI） | `archive-failed` → 本轮作废 |
| 原子写 `digest.json` | **唯一实现**：`store.write_snapshot` | 走 core | 走 core | `write-failed` |
| 跨进程锁 / 去抖 | **唯一实现**：`lock.*`（flock / msvcrt / claim 文件三级） | 同进程调用 | 经 CLI 的 `claim` / `finish` | 拿不到锁 → `busy`，跳过本轮 |
| 单实例定时线程 | interval 值来自 core config | ✅ gateway 进程内线程，常驻锁 | ❌ 不做（见 §2） | — |
| 「每轮结束」触发 | — | `on_session_end` hook + 600s 双去抖 | `agent/turn-stopping` 事件 + `debounceMinutes` | 触发缺失 → 只剩命令与 cron |
| 命令面 | 文案在 `render.HELP` / `render.render_view` / `render.render_history` | `ctx.register_command('session-digest')` | `ctx.commands.register({name:'session-digest'})` | — |
| 工具面 | — | 无 | 无（显式选择：命令 + 文件契约够用） | — |
| 注入 system prompt | — | 无（消费方是文件读者，不是本插件） | 无 | — |
| 宿主中立调度 | CLI `run`（外部 LLM） | 可选：cron 跑 CLI | `bin/digest-once.mjs` | 宿主不在跑也能出摘要 |
| 只读保证 | — | `sqlite3.connect('file:...?mode=ro', uri=True)` | `fs.readFileSync` | 无写入路径 |

**共享层不 import 任何宿主 SDK**：`grep -rn "hermes\|dsh\|cordis" core/` 只应命中
注释与文档字符串（`tests/run_all.py` 不检查这条，review 时人工看）。

---

## 2. 每端怎么触发

| 触发 | Hermes | DSH | 说明 |
|---|---|---|---|
| 每轮/会话结束 | `on_session_end`（实际是每轮结束）→ 后台线程 | `agent/turn-stopping`（turn 收尾）→ `queueMicrotask` | 都不阻塞收尾 |
| 定时 | gateway 进程内线程，`interval_minutes`（默认 30） | **不做**，交给 OS/WSL cron 调 `bin/digest-once.mjs` | DSH `schedule_*` 是「向会话投递 prompt」的 agent 任务，会花 token 且要求 Host 在跑，不能当 cron（规范 §12.11） |
| 手动 | `/session-digest now` | `/session-digest now` | 两者都强制 `debounceMinutes=0` |

DSH 没有原生 `on_session_end` 的等价 hook；`agent/turn-stopping` 语义是「本 turn 即将
收尾」——用它加上去抖，效果等同 Hermes 侧「每轮结束」，名字差异见 §6 已知差异。

---

## 3. 安装

### 3.1 Hermes（profile 插件，**用软链，不要拷贝**）

```bash
# 1) 配置
cp adapters/hermes/config.example.json adapters/hermes/config.json   # 按需改

# 2) 软链目录（软链单文件会被 atomic rename 冲掉，别那么干）
ln -s /path/to/session-digest/adapters/hermes <profile>/plugins/session-digest

# 3) 启用（config.yaml 的 plugins.enabled 里加 session-digest）
# 4) 重启网关（__init__.py 改动必须重启，会话内重启会被守卫拦）
```

验证新代码生效：

```bash
grep -E "session-digest (registered|timer-owner)" <profile>/plugins/session-digest/logs/digest.log | tail -3
```

应看到 `registered core=1.0.0 profile=<name>`（旧版没有 `core=` 字段，有它即为新版）。

**数据根**：默认是插件目录下的 `state/`、`logs/`（升级前后路径不变）。
想换位置就设 `SESSION_DIGEST_HOME`。两端共用一份摘要时，两边的 `--home` /
`SESSION_DIGEST_HOME` 指同一个目录。

### 3.2 DSH（bundle，开发期用软链 `link:`）

DSH 认的是 `package.json` 里的 **`dsh.bundle.patch`** 字段，本仓库指向
[`adapters/dsh/cordis.patch.yml`](../adapters/dsh/cordis.patch.yml)：

```json
"dsh": {
  "manifestVersion": 1,
  "bundle": { "patch": "./cordis.patch.yml" }
}
```

```
plugin_manager install_bundle  target=<仓库绝对路径>/adapters/dsh
```

或手工（等价于 `plugin_manager` 做的事，仅排障时用）：在 profile 的
`package.json` 里加
`"@chipspark/dsh-plugin-session-digest": "link:<仓库绝对路径>/adapters/dsh"`，
并把包名追加进 `dsh.profile.bundles`。

配置键（`cordis.patch.yml` 里的 `config`）：

| 键 | 默认 | 含义 |
|---|---|---|
| `home` | `$SESSION_DIGEST_HOME` 或 `~/.session-digest` | 数据根（digest.json / archive.jsonl / 锁） |
| `sessionsRoot` | `$DSH_HOME/sessions` | DSH 会话存储根 |
| `python` | Windows `python`，其他 `python3` | 跑 core CLI 的解释器 |
| `configPath` | `<home>/config.json` | core 配置（窗口/去重阈值都在这里） |
| `provider` / `model` | 空 = 宿主默认模型 | 摘要用哪条模型路由 |
| `maxTokens` | 1200 | 模型输出上限 |
| `trigger` | `turn-end` | `turn-end` 或 `off` |
| `debounceMinutes` | 10 | 进程内去抖（core 还会再闸一次） |
| `includeSubagents` | false | 是否把 subagent 会话也算进摘要 |

**阈值只在 core 的 `config.json`**：DSH 适配器只从同一个文件里读 `window_hours`
做「哪些文件值得解码」的粗筛，不定义第二份真值。

验证新代码生效：

```
/session-digest help
```

并在插件日志里找 `[session-digest] mounted home=... sessions=... python=... trigger=...`。

---

## 4. 降级行为（fail-open / fail-closed）

| 情况 | 行为 | 类别 |
|---|---|---|
| core 缺失 / `digest_cli.py` 找不到 | DSH 抛明确错误，命令返回 `kind:'error'`；不会静默返回空摘要 | **fail-closed** |
| Python 解释器不可用 | 同上，错误里带完整命令与 stderr 前 400 字 | **fail-closed** |
| `transcript` 不符合契约 | `transcript-invalid`，本轮作废，旧快照保留 | **fail-closed** |
| 模型输出不是 JSON | 用 `retry_messages` 以 temperature 0 重试一次；仍失败 → `llm-failed` | fail-open（不写坏数据） |
| 模型返回了但字段超长 | core 的 `clip` 按句读截断，不报错 | fail-open（截断） |
| `ctx.llm` 缺失 / 无 provider | DSH 命令返回 error，事件触发路径只记日志 | **fail-closed** |
| 宿主默认模型服务缺失且未配置 provider/model | 明确抛「拿不到 provider/model」 | **fail-closed** |
| 归档写失败 | 本轮作废，`digest.json` 保持旧值 | fail-open（保旧值） |
| 窗口内无会话 | `no-sessions`，不写快照也不写归档 | fail-open |
| 跨进程锁被占 | `busy`，跳过本轮 | fail-open |
| 去抖窗口内 | `debounced`，连 LLM 都不调 | fail-open（省钱） |
| 另一端没装 | 完全无影响；两端只靠文件契约耦合 | 独立安装 |
| DSH 会话文件尾部撕裂帧 | 只保留能解的完整帧，记 `torn-frame` warning | fail-open |

**没有静默降级**：每一种「没做成」都返回带 `reason` 的结构或写一行日志，不存在
「看起来在拦其实没拦」的状态。

---

## 5. 健康检查与回滚

### 5.1 一条命令证明它在工作

```bash
python core/bin/digest_cli.py --home <home> view
```

有输出 = core 与数据目录都正常。再看锁与上次运行时间：

```bash
ls -la <home>/state/           # digest.json / archive.jsonl / last-run / *.lock
tail -5 <home>/logs/digest.log # 每轮一行：digest ok reason=... sessions=... archive=...B
```

DSH 侧额外证据：`/session-digest view` 能回显摘要；文件 `state/digest.json` 的
`updated_at` 在最近一个 `interval`/`debounce` 窗口内。

### 5.2 回滚

| 端 | 步骤 |
|---|---|
| Hermes | `rm <profile>/plugins/session-digest`（软链）→ 从 `config.yaml` 的 `plugins.enabled` 移除 `session-digest` → 重启网关 |
| DSH | `plugin_manager remove_bundle target=@chipspark/dsh-plugin-session-digest` → 重启 DSH |
| 数据 | `state/` 整个目录是自包含的：想彻底重来就删目录；想保留历史就只删 `digest.json`（下一轮重建）。`archive.jsonl` 是 append-only，任何时候都可以人工按行删 |
| 配置 | `config.json` 改回旧值不需要重启 Hermes（mtime 缓存会自动重载），DSH 需要重启 |

**切换判据**（沿用规范 §10）：连续 24h 无 `*-failed`/`*-crash` 日志、两侧
`/session-digest view` 都正常、`summary` 内容合理，才算切换完成。

**旧版回退**：原单文件插件（`__init__.py` 631 行）与本适配器行为对齐，回退即把旧
目录放回 `<profile>/plugins/session-digest` 并重启。旧版读的是同一个
`state/digest.json` 形状（v2），历史归档天然兼容。

---

## 6. 已知差异与未验证项（诚实清单）

### 6.1 两端行为差异

| 差异 | 原因 | 影响 |
|---|---|---|
| `chat_type` 取值不同（`dm`/`group` vs `session`） | DSH 没有 dm/group 概念 | `digest.json` 的 `sessions[].chat_type` 两端不同；`summary` 不受影响 |
| 会话排序依据 | Hermes 用 `last_activity_at`；DSH 用事件流里最大 `time` | 极端情况下同一会话的「新旧」判定可能差一次事件 |
| `exclude_chat_ids` | Hermes 的 chat_id 概念；DSH 无 chat_id | DSH 侧该配置无效（不报错） |
| 定时 | Hermes 内置线程；DSH 靠 OS cron | DSH 不装 cron 就没有定时，只有事件与命令 |
| subagent 会话 | Hermes 无对应概念（已由 `source != 'cron'` 过滤） | DSH 默认排除 `origin=subagent` / `delegationDepth>0` |
| 命令参数语法 | `register_command(raw_args:str)` | DSH 的 `rawInput` 是整行去掉命令名后的部分 | 两端 `view`/`history`/`now`/`help` 文案一致 |

### 6.2 未验证项（不要当成已验证）

1. **DSH 内 `ctx.llm.stream` 的端到端调用未在真实会话里跑过。** 服务契约由
   `cordis_inspect` 实测确认（`Service.listService("llm")`，2026-12-01），适配器用
   fake ctx 测过；但没有在真宿主里跑过一次真实摘要——本轮明确禁止安装到 live profile。
2. **外部 OpenAI 兼容 API 路径（`bin/digest-once.mjs` 的默认 LLM）从未对真实端点发过
   请求。** `llm_external.VERIFIED = False`，只有 fake transport 单测。
3. **DSH bundle 已安装进 desktop profile（2026-12-01 22:24），但尚未重启验证。** 安装用 `plugin_manager install_bundle`；profile `package.json` 的 bundles 已含 `@chipspark/dsh-plugin-session-digest`，`cordis.patch.yml` 加了 `home: 'D:\dsh\session-digest'` 覆盖。首次重启后要验证 `/session-digest help` 与 `D:\dsh\session-digest\digest.json`。
4. **Hermes 安装已在 2026-12-01 21:11 实机验证**（真目录 + `__init__.py`/`plugin.yaml` 文件软链；`state/`、`logs/`、`config.json` 留在 profile 插件目录），见 §7。原「软链安装未实机」的待办已关闭。
5. **`on_session_end` 的 600s 双去抖是原插件经验值**，未在真机上重新标定。

### 6.3 开源边界

- 仓库只含机制：代码、契约、测试、文档、只读取证脚本。
- **零真实会话数据**：`tests/fixtures/` 全部新写；`tools/probe-*.mjs` 只打印统计
  不落盘；`state/`、`logs/`、`config.json` 全部在 `.gitignore` 里。
- 密钥零出现：DSH 路径不需要 key（走宿主 `ctx.llm`）；可选外部 API 路径只读
  环境变量名，仓库里没有默认 key。

---

## 7. Live 安装验证（2026-12-01 21:11，Hermes）

**安装形态**：`<profile>/plugins/session-digest` 是**真目录**；`__init__.py` 与 `plugin.yaml` 是指向本仓 `adapters/hermes/` 的**文件软链**；`state/`、`logs/`、`config.json` 留在 profile 插件目录（运行期数据不进仓库）。这样 `BASE`（插件目录）与 `_repo_root()`（`resolve()` 到仓库根）都正确，仓库 `git status` 保持干净。

**实测**：
```
2026-12-01 21:11:27 timer-owner
2026-12-01 21:11:27 registered core=1.0.0 profile=chips
2026-12-01 21:11:38 digest ok reason=timer sessions=8 archive=786039B
digest.json  v=2  updated_at=2026-12-01T21:11:38  sessions=8
```

**回滚**：`ops/_rollback-digest-adapter.sh`（把 live 插件恢复成旧单文件 + 运行期数据放回）；或直接删真目录、把 `.brain/migrations/2026-12-01-exec-plan/session-digest-live/` 拷回。

**DSH 侧已安装、待重启验证**：bundle 已进 desktop profile（`@chipspark/dsh-plugin-session-digest`），`home=D:\dsh\session-digest`；重启后用 `/session-digest help` 与 `D:\dsh\session-digest\digest.json` 验收。`ctx.llm.stream` 仍只在 fake ctx 与契约层验证过。

**2026-12-01 22:34 实机修复（锁）**：live 后发现 CLI 短进程在 flock 已被网关持有时会退回 `.claim` 文件，错误地打出 `timer-owner` 并留下陈旧 claim。已修 `core/digest_core/lock.py`：有 `fcntl`/`msvcrt` 原语时，`acquire_persistent`/`run_guard` 拿不到锁一律返回 False（跳过），不再退化到 claim；只有两种原语都不可用时才用 claim。修复后重启网关实测 `timer-owner → digest ok sessions=5`、无残留 claim。
