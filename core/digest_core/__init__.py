"""session-digest core —— 宿主无关的跨会话摘要内核。

不 import 任何宿主 SDK（hermes / dsh / cordis）。两个适配器都只做三件事：
读本端会话存储 → 归一化成 `contracts/transcript.schema.json` → 调本包。

公开入口：
    from digest_core import Paths, pipeline, transcript, render, config, llm_external

典型用法（进程内，Hermes 就是这样）：
    paths = Paths.under(plugin_dir).ensure()
    cfg = config.ConfigFile(paths.config).load()
    result = pipeline.guarded(paths, cfg, transcript_payload, summarize, reason="session-end")

典型用法（跨进程，DSH 的 JS 适配器就是这样）：见 `digest_core.cli`。
"""

from __future__ import annotations

__version__ = "1.0.0"
CONTRACT_DIGEST_VERSION = 2
CONTRACT_TRANSCRIPT_VERSION = 1

from . import archive, cli, config, llm_external, lock, normalize, parse, pipeline, prompt, render, store, transcript  # noqa: E402
from .pipeline import Paths  # noqa: E402

__all__ = [
    "CONTRACT_DIGEST_VERSION",
    "CONTRACT_TRANSCRIPT_VERSION",
    "Paths",
    "__version__",
    "archive",
    "cli",
    "config",
    "llm_external",
    "lock",
    "normalize",
    "parse",
    "pipeline",
    "prompt",
    "render",
    "store",
    "transcript",
]
