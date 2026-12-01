# session-digest

> GitHub: https://github.com/FSWei/session-digest · Gitee: https://gitee.com/FSW_ei/session-digest

把「他最近在忙什么」压成一句话，落到一份 JSON 里，给陪伴型 AI / 记忆插件只读消费。

一个宿主无关内核（纯 Python）加两个薄适配器：**Hermes**（只读 `state.db`）与
**DeepSeek Harness**（只读 DSH 的 `session.vN.jsonl.zstd`）。两份实现共用同一套
提示词、窗口规则、去重与归档顺序，跨端不会漂移。

```
读会话（各宿主只读） → 归一化成 transcript 契约 → 内核决定摘要什么 → 宿主 LLM 出文本
      → 内核解析/截断/归档/原子写 digest.json
```

## 这个仓库给谁

- 想让 agent 知道「用户最近在忙什么」，但不想把整段对话塞进 prompt 的人；
- 同时用 Hermes 与 DSH、希望两边看到同一份摘要的人；
- 想照抄「core + 薄适配器」双端结构的人（本仓库是按该方法论落地的完整样例）。

**不做什么**（避免误装）：

- 不做对话检索/向量库 —— 只产一份 ≤8 条会话的一句话摘要，不是记忆系统；
- 不写任何宿主原生库 —— 对 `state.db` 与 DSH 会话文件**全程只读**；
- 不替你选模型 —— Hermes 用 `ctx.llm`，DSH 用 `ctx.llm.stream`，模型来自宿主配置；
- 不上传任何数据 —— 唯一的网络出口是可选的「外部 OpenAI 兼容 API」，默认不使用。

## 目录

| 路径 | 内容 |
|---|---|
| [`core/digest_core/`](core/digest_core/) | 宿主无关内核：配置、窗口选择、提示词、宽松 JSON 解析、归档去重、锁、原子写、命令文案 |
| [`core/bin/digest_cli.py`](core/bin/digest_cli.py) | 内核 CLI（给 JS 适配器用；subcommand：claim/prepare/finish/run/view/history/help） |
| [`adapters/hermes/`](adapters/hermes/) | Hermes 插件：`__init__.py` + `plugin.yaml`，只读 `state.db` + `ctx.llm.complete` |
| [`adapters/dsh/`](adapters/dsh/) | DSH bundle：`index.js` + `cordis.patch.yml`，多帧 zstd 解码 + `ctx.llm.stream` |
| [`contracts/`](contracts/) | `digest.schema.json`（快照 v2）、`transcript.schema.json`（适配器 → 内核 v1） |
| [`tests/`](tests/) | 三个测试套件 + 双端一致性向量 + 共享期望快照，`tests/RESULTS.md` 是真跑输出 |
| [`docs/ADAPTERS.md`](docs/ADAPTERS.md) | 能力矩阵、安装、降级、回滚、健康检查 |
| [`tools/`](tools/) | DSH 存储格式取证脚本（只读，用来复现本文的实测结论） |

## 快速开始

### 只有 Hermes

```bash
cp adapters/hermes/config.example.json adapters/hermes/config.json
ln -s /path/to/session-digest/adapters/hermes <profile>/plugins/session-digest
# 重启 Hermes 网关，然后在会话里：
/session-digest now
```

### 只有 DSH

```
plugin_manager install_bundle  target=<仓库绝对路径>/adapters/dsh
# 重启 DSH，然后在会话里：
/session-digest help
```

### 两端都要

两个适配器可以同时装：它们写的是**同一份** `digest.json`（`--home` 指同一目录即可），
内核的跨进程锁保证只有一个写者。详见 [`docs/ADAPTERS.md`](docs/ADAPTERS.md)。

### 跑测试

```bash
python tests/run_all.py
```

无第三方依赖：Python 只用标准库；Node 测试用 `node --test`（要求 Node ≥ 22.15，
因为要用内建 zstd 解码）。真跑输出见 [`tests/RESULTS.md`](tests/RESULTS.md)。

## 数据契约（两个文件）

`state/digest.json` — 当前快照，schema 见 [`contracts/digest.schema.json`](contracts/digest.schema.json)：

```json
{
 "v": 2,
 "updated_at": "2026-12-01T20:35:01",
 "window_hours": 6,
 "summary": "他在把 session-digest 拆成内核加两个适配器…",
 "projects": ["session-digest", "DSH"],
 "mood": "忙碌",
 "sessions": [{"chat_type": "dm", "title": "双端插件改造", "gist": "拆分 core 与适配器"}],
 "session_count": 2,
 "reason": "timer"
}
```

`state/archive.jsonl` — append-only 总归档，一行一条同形状快照；相同/高度相似的摘要
不会重复写（`dedupe_ratio` 控制）。消费方只读，不需要知道哪个宿主写的。

## 三个不变量

1. **先归档、再覆盖快照**：归档失败则本轮作废，`digest.json` 保持旧值——绝不出现
   「快照更新了但历史没留」。
2. **空窗口不落盘**：窗口内没有会话时既不写快照也不写归档，避免把上一份有效摘要
   静默清空。
3. **策略只在 core**：窗口、条数、去重阈值、提示词、截断长度只存在于
   `core/digest_core/`；适配器里出现第二个阈值就是 bug。

## 隐私

`digest.json` 里是**你自己会话的概括**——它会写进你的本地目录，不会离开你的机器。
仓库本身不含任何真实会话数据：测试 fixture 全部新写。
`summary`/`gist` 由提示词要求「不复述原话、不写敏感细节（密码/密钥/身份证/金额）」，
但这是提示词约束而非硬保证：**在你信任的本地模型上跑，不要把 `digest.json` 提交到公开仓库**
（`.gitignore` 已覆盖 `state/`）。

## 许可证

MIT，见 [`LICENSE`](LICENSE)。
