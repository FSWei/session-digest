# 架构：为什么是 core + 两个薄适配器

一句话：**规则只有一份，数据形状只有一个契约，宿主差异被压到两个回调里。**

## 1. 形态判据（为什么不是"两个实现"）

按《双端插件改造规范》§3 的判定树：

- 这个能力宿主原生有吗？—— 没有。宿主原生只有「会话存储」与「调模型」，没有跨会话摘要。
- 只依赖文件/标准库吗？—— 大部分是（归档、去重、锁、截断、提示词），但**取数**
  和**调 LLM** 是宿主专属。
- 包装了宿主原生 API 吗？—— 是：Hermes `state.db` + `ctx.llm.complete`；DSH 会话文件 +
  `ctx.llm.stream`。
- 原仓库身份宿主专属且必须独立发布吗？—— 不是（公开版从未发布，只有一份 631 行单文件）。

→ 结论：**同仓 core + adapters（形态 B）**，不新造第二套实现、也不并进别的仓库。

## 2. 分层与依赖方向

```
contracts/            ← 只有 JSON Schema，无代码
   ↑                            ↑
core/digest_core/  ── 纯 Python，不 import 任何宿主
   ↑                            ↑
adapters/hermes/         adapters/dsh/
(进程内 import)          (子进程调 CLI)
```

依赖方向单向：适配器依赖 core，core 谁都不依赖。`core/` 里出现 `import hermes`、
`require('@deepseek-ai/...')` 之类，就是架构失败。

## 3. 两个注入点

core 的 `pipeline.run/guarded` 只认两个回调：

```python
collector(transcript_payload) -> list[session]   # 本端会话（已被 core 的窗口规则裁过）
summarize(messages, attempt)  -> str             # 宿主 LLM 的原始文本
```

- **Hermes**：`_collect()` 读 SQLite；`_summarize()` 包 `ctx.llm.complete`，并用
  `_profile_scope()` 装 profile 密钥作用域（后台线程必须）。
- **DSH**：跨进程。JS 侧读会话文件、构造 transcript、调 `ctx.llm.stream` 拿文本；
  Python 侧经 CLI 做 `prepare`（出请求计划）与 `finish`（解析+落盘）。
  中间只走「临时 JSON 文件 + 单行 JSON stdout」。

跨进程不是妥协，是**契约化的好处**：DSH 侧拿不到 Python 的函数，也就不可能偷偷
实现第二套解析/阈值。

## 4. 一轮摘要的时序（两个宿主同序）

```
1 enabled? 否 → {"ok":false,"reason":"disabled"}
2 取数      → transcript（契约 v1）
3 窗口/排除/条数/每会话条数（core）
4 空 → 记 skip=no-sessions，不写任何文件（保护旧快照）
5 取锁（flock/msvcrt/claim 三级）+ 标记 last-run（跨进程去抖）
6 summarize（attempt 0，temperature 0.2）
7 宽松解析失败 → attempt 1（temperature 0，附「只输出 JSON」提示）
8 归一化 + 自检（字段/长度/条数）
9 append archive.jsonl（去重：完全相同 / 相似度 ≥ dedupe_ratio 则跳过）
10 原子写 digest.json（tmp + os.replace）
11 归档裁剪（archive_keep_days>0 时）
12 记一行 digest ok reason=... sessions=... archive=...B
```

第 9、10 步的顺序是硬不变量：**归档失败就不覆盖快照**。

## 5. 为什么 DSH 侧要拆 `claim` / `prepare` / `finish`

LLM 调用发生在 JS 里，而锁与落盘在 Python 里，一个进程干不了。所以：

- `claim`：先抢一次锁并写 `last-run`，窗口内跑过就直接放弃 —— 省一次 LLM 花费；
- `prepare`：无副作用，出 messages（含 `retry_messages`）；
- `finish`：在锁内解析 + 归档 + 落盘。

去重兜底在 `finish`（对比上一条归档记录），所以即使两个进程都过了 `claim`，
也只有一个能真正写入。

## 6. 数据契约

| 契约 | 版本 | 谁读 | 谁写 |
|---|---|---|---|
| `contracts/transcript.schema.json` | 1 | core | 两个适配器 |
| `contracts/digest.schema.json` | 2 | 任何消费方（chitchat / persona / 你自己的脚本） | core 单写者 |
| `state/archive.jsonl` | 同 digest v2，一行一条 | 消费方只读 | core 单写者 |

契约带版本号：`digest.v` 变 3 时，消费方可以按版本分支；`transcript.v` 变 2 时，
适配器必须同步升级（core 会以 `transcript-invalid` 硬拒旧版本，不猜）。

## 7. 单写者与并发

- 同一份 `home` 只有一个写者：跨进程锁 + 归档去重双保险。
- Hermes 的定时线程独占常驻锁（`timer.lock`），只有抢到的进程跑定时。
- DSH 侧没有常驻线程，因此不存在「两个 DSH 进程各跑一个定时器」的问题；
  cron 与 in-host 同时触发时，`claim` 的 `last-run` 会挡住第二个。
