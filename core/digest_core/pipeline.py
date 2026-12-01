"""编排：唯一实现「取数 → 摘要 → 归档 → 快照」顺序的地方。

两个适配器都不许复制这段逻辑。适配器只提供两个回调：
  - collector(transcript)  → 本端会话列表（已过 core 的窗口选择）
  - summarize(messages)    → 宿主 LLM 的原始文本输出

Hermes 会在自己的 `_profile_scope()` 里包住这两个回调（后台线程调 LLM 需要
profile 密钥作用域），DSH 会用 `ctx.llm.stream` 组装文本。这是两端唯一的实质差异。
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from . import archive as archive_mod
from . import config as config_mod
from . import lock as lock_mod
from . import normalize as normalize_mod
from . import parse as parse_mod
from . import prompt as prompt_mod
from . import store as store_mod
from . import transcript as transcript_mod


@dataclass(frozen=True)
class Paths:
    """一轮摘要需要知道的全部路径。适配器决定 base 在哪。"""

    base: Path
    state: Path
    logs: Path
    out: Path
    history: Path
    archive: Path
    lock: Path
    runlock: Path
    lastrun: Path
    config: Path

    @classmethod
    def under(cls, base) -> "Paths":
        base = Path(base)
        state = base / "state"
        return cls(
            base=base,
            state=state,
            logs=base / "logs",
            out=state / "digest.json",
            history=state / "history",
            archive=state / "archive.jsonl",
            lock=state / "timer.lock",
            runlock=state / "run.lock",
            lastrun=state / "last-run",
            config=base / "config.json",
        )

    def ensure(self) -> "Paths":
        self.state.mkdir(parents=True, exist_ok=True)
        self.logs.mkdir(parents=True, exist_ok=True)
        return self


def make_logger(paths: Paths):
    def log(line: str) -> None:
        try:
            with open(paths.logs / "digest.log", "a", encoding="utf-8") as f:
                f.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} {line}\n")
        except Exception:
            pass

    return log


def _summarize(sessions: list[dict], summarize, log) -> dict | None:
    """两次尝试：第二次追加「只要纯 JSON」提示。与原 `_summarize` 一致。"""
    if not sessions:
        return None
    last_err = ""
    for attempt in range(2):
        try:
            messages = prompt_mod.build_messages(sessions, retry=attempt == 1)
            raw = summarize(messages, attempt)
            data = parse_mod.parse_json_loose(raw or "")
            if isinstance(data, dict):
                if attempt:
                    log("summarize-retry ok")
                return data
            last_err = f"JSONDecodeError attempt={attempt + 1}"
        except Exception as e:  # noqa: BLE001 - 任何 LLM 异常都不能冒泡到宿主
            last_err = f"{type(e).__name__}: {e}"
        if attempt == 0:
            log(f"summarize-retry-needed {last_err}")
    log(f"summarize-failed {last_err}")
    return None


def run(paths: Paths, cfg: dict, payload: dict, summarize, reason: str = "timer",
        log=None) -> dict:
    """跑一轮摘要（不含跨进程互斥），返回 {ok, reason?, data?}。"""
    log = log or make_logger(paths)
    if not cfg.get("enabled", True):
        return {"ok": False, "reason": "disabled"}
    try:
        transcript_mod.validate(payload)
    except transcript_mod.TranscriptError as e:
        log(f"transcript-invalid {e}")
        return {"ok": False, "reason": "transcript-invalid", "detail": str(e)}
    sessions = transcript_mod.select_sessions(payload, cfg)
    if not sessions:
        # 空窗口：不写 digest.json、不写归档——避免把上一份有效摘要静默清空
        log(f"digest skip=no-sessions reason={reason}")
        return {"ok": True, "reason": "no-sessions"}
    result = _summarize(sessions, summarize, log)
    if not result:
        return {"ok": False, "reason": "llm-failed"}
    data = normalize_mod.normalize(result, len(sessions), cfg, reason)
    problems = normalize_mod.validate(data)
    if problems:
        log(f"normalize-invalid {','.join(problems)}")
        return {"ok": False, "reason": "normalize-invalid", "detail": problems}
    # 顺序：先归档、再覆盖快照。归档失败就放弃本轮 ——
    # 宁可 digest.json 停在旧值，也不出现「快照更新了但历史没留」。
    if not archive_mod.append(paths.archive, paths.history, cfg, data, log):
        return {"ok": False, "reason": "archive-failed"}
    try:
        store_mod.write_snapshot(paths.out, data)
    except Exception as e:
        log(f"write-failed {e}")
        return {"ok": False, "reason": "write-failed"}
    archive_mod.prune(paths.archive, cfg, log)
    try:
        asize = paths.archive.stat().st_size
    except Exception:
        asize = 0
    log(f"digest ok reason={reason} sessions={len(sessions)} archive={asize}B")
    return {"ok": True, "data": data}


def guarded(paths: Paths, cfg: dict, payload: dict, summarize, reason: str = "timer",
            log=None) -> dict:
    """对外入口：跨进程互斥 + 去抖，避免两个进程各跑一遍花两次钱。"""
    log = log or make_logger(paths)
    with lock_mod.run_guard(paths.runlock) as ok:
        if not ok:
            log(f"digest skip=busy reason={reason}")
            return {"ok": False, "reason": "busy"}
        lock_mod.mark_run(paths.lastrun)
        return run(paths, cfg, payload, summarize, reason=reason, log=log)


def debounced(paths: Paths, seconds: float) -> bool:
    return lock_mod.recent_run(paths.lastrun, seconds)


def claim(paths: Paths, cfg: dict, seconds: float = 0.0, log=None) -> dict:
    """DSH 两段式 CLI 用：先占位去抖，再在外部调 LLM，最后 finish。

    返回 {"ok": True} 表示可以继续；{"ok": False, "reason": "debounced"} 表示
    窗口内已经跑过，调用方应直接放弃（省一次 LLM 花费）。
    """
    log = log or make_logger(paths)
    if not cfg.get("enabled", True):
        return {"ok": False, "reason": "disabled"}
    if seconds > 0 and lock_mod.recent_run(paths.lastrun, seconds):
        log(f"digest skip=debounce reason=claim gap<{int(seconds)}s")
        return {"ok": False, "reason": "debounced"}
    with lock_mod.run_guard(paths.runlock) as ok:
        if not ok:
            log("digest skip=busy reason=claim")
            return {"ok": False, "reason": "busy"}
        lock_mod.mark_run(paths.lastrun)
    return {"ok": True}


def prepare(paths: Paths, cfg: dict, payload: dict, reason: str = "timer", log=None) -> dict:
    """构造 LLM 请求计划（不写任何状态文件）。"""
    log = log or make_logger(paths)
    transcript_mod.validate(payload)
    sessions = transcript_mod.select_sessions(payload, cfg)
    if not sessions:
        log(f"digest skip=no-sessions reason={reason}")
        return {"ok": True, "reason": "no-sessions"}
    return {
        "ok": True,
        "reason": reason,
        "v": 1,
        "session_count": len(sessions),
        "messages": prompt_mod.build_messages(sessions, retry=False),
        "retry_messages": prompt_mod.build_messages(sessions, retry=True),
        "temperature": [prompt_mod.temperature_for(0), prompt_mod.temperature_for(1)],
        "cfg": {
            "window_hours": cfg.get("window_hours", 6),
            "dedupe_ratio": cfg.get("dedupe_ratio", 0.75),
            "archive_keep_days": cfg.get("archive_keep_days", 0),
            "history_enabled": cfg.get("history_enabled", True),
        },
    }


def finish(paths: Paths, cfg: dict, plan: dict, raw_text: str, log=None) -> dict:
    """第二段：解析 + 归一化 + 归档 + 快照，全部在 run 锁内完成。"""
    log = log or make_logger(paths)
    if not plan.get("ok"):
        return plan
    if plan.get("reason") == "no-sessions":
        return {"ok": True, "reason": "no-sessions"}
    with lock_mod.run_guard(paths.runlock) as ok:
        if not ok:
            log("digest skip=busy reason=finish")
            return {"ok": False, "reason": "busy"}
        result = parse_mod.parse_json_loose(raw_text or "")
        if not isinstance(result, dict):
            log("summarize-failed JSONDecodeError attempt=final")
            return {"ok": False, "reason": "llm-failed"}
        session_count = int(plan.get("session_count") or 0)
        data = normalize_mod.normalize(result, session_count, cfg, plan.get("reason", "cron"))
        problems = normalize_mod.validate(data)
        if problems:
            log(f"normalize-invalid {','.join(problems)}")
            return {"ok": False, "reason": "normalize-invalid", "detail": problems}
        if not archive_mod.append(paths.archive, paths.history, cfg, data, log):
            return {"ok": False, "reason": "archive-failed"}
        try:
            store_mod.write_snapshot(paths.out, data)
        except Exception as e:
            log(f"write-failed {e}")
            return {"ok": False, "reason": "write-failed"}
        archive_mod.prune(paths.archive, cfg, log)
        log(f"digest ok reason={data['reason']} sessions={session_count}")
        return {"ok": True, "data": data}


def load_config(paths: Paths) -> config_mod.ConfigFile:
    return config_mod.ConfigFile(paths.config)


def dumps(obj) -> str:
    return json.dumps(obj, ensure_ascii=False)


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


__all__ = [
    "Paths",
    "claim",
    "debounced",
    "dumps",
    "finish",
    "guarded",
    "load_config",
    "make_logger",
    "now_iso",
    "prepare",
    "run",
    "time",
]
