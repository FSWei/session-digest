"""transcript 契约的校验与窗口选择。

窗口/排除/条数上限这些「策略数字」必须落在 core——适配器只负责取数据，
不许各自实现一套阈值（规范 §2.2「规则一份」）。
"""

from __future__ import annotations

import time

CONTRACT_VERSION = 1
REQUIRED_SESSION_FIELDS = ("session_id", "chat_type", "title", "last_at", "user_texts")


class TranscriptError(ValueError):
    """transcript 不符合契约。适配器必须把它当硬错误，不要静默降级成空摘要。"""


def validate(payload: dict) -> dict:
    """校验并返回 payload；不合格抛 TranscriptError。"""
    if not isinstance(payload, dict):
        raise TranscriptError("transcript 不是 object")
    if payload.get("v") != CONTRACT_VERSION:
        raise TranscriptError(f"transcript.v={payload.get('v')!r}，期望 {CONTRACT_VERSION}")
    sessions = payload.get("sessions")
    if not isinstance(sessions, list):
        raise TranscriptError("sessions 不是数组")
    declared = payload.get("session_count")
    if declared is not None and declared != len(sessions):
        raise TranscriptError(f"session_count={declared} 与 sessions 长度 {len(sessions)} 不符")
    for i, s in enumerate(sessions):
        if not isinstance(s, dict):
            raise TranscriptError(f"sessions[{i}] 不是 object")
        for f in REQUIRED_SESSION_FIELDS:
            if f not in s:
                raise TranscriptError(f"sessions[{i}] 缺少 {f}")
        if not isinstance(s["user_texts"], list):
            raise TranscriptError(f"sessions[{i}].user_texts 不是数组")
        try:
            float(s["last_at"])
        except (TypeError, ValueError):
            raise TranscriptError(f"sessions[{i}].last_at 不是可转成秒的数值: {s['last_at']!r}")
    return payload


def select_sessions(payload: dict, cfg: dict, now: float | None = None) -> list[dict]:
    """按窗口/排除/条数/每会话条数选出要送进 LLM 的会话。

    与 Hermes 原 `_collect` 的语义一致：
      - 只要 last_at 在窗口内的；
      - 跳过 chat_id 命中 exclude_chat_ids 的；
      - 没有可用 user_texts 的会话整条跳过（不计入 max_sessions）；
      - 按 last_at 倒序，最多 max_sessions 条；
      - 每个会话取最近 max_messages_per_session 条用户消息，再翻回时间正序。
    """
    now = time.time() if now is None else now
    window_hours = float(cfg.get("window_hours", 6))
    cutoff = now - window_hours * 3600
    exclude = {str(x) for x in (cfg.get("exclude_chat_ids") or [])}
    max_sessions = int(cfg.get("max_sessions", 8))
    per_session = int(cfg.get("max_messages_per_session", 12))

    candidates = []
    for s in payload.get("sessions") or []:
        try:
            last_at = float(s.get("last_at"))
        except (TypeError, ValueError):
            continue
        if last_at <= cutoff:
            continue
        chat_id = s.get("chat_id")
        if chat_id and str(chat_id) in exclude:
            continue
        candidates.append((last_at, s))
    candidates.sort(key=lambda x: x[0], reverse=True)

    out = []
    for last_at, s in candidates:
        texts = [str(t)[:200] for t in (s.get("user_texts") or [])]
        texts = [t for t in texts if len(t.strip()) > 1]
        if not texts:
            continue
        out.append(
            {
                "session_id": s.get("session_id"),
                "chat_id": s.get("chat_id"),
                "chat_type": s.get("chat_type"),
                "title": s.get("title") or "",
                "last_at": last_at,
                "user_texts": texts[-per_session:],
            }
        )
        if len(out) >= max_sessions:
            break
    return out
