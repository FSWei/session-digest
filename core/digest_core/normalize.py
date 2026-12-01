"""把模型输出归一化成 digest v2 快照。

逐条对应原插件的 `data = {...}` 构造块：字段顺序、截断上限、会话条数上限、
以及「chat_type/title/gist 都强制转 str 再截断」的容错，全部保留。
"""

from __future__ import annotations

from datetime import datetime

from .parse import clip

CONTRACT_VERSION = 2


def normalize(result: dict, session_count: int, cfg: dict, reason: str,
              now: datetime | None = None) -> dict:
    """result = 模型解析出的 dict；返回可直接落盘的 digest v2。"""
    data = {
        "v": CONTRACT_VERSION,
        "updated_at": (now or datetime.now()).isoformat(timespec="seconds"),
        "window_hours": cfg.get("window_hours", 6),
        "summary": clip(result.get("summary", ""), 160),
        "projects": [str(p)[:30] for p in (result.get("projects") or [])][:3],
        "mood": str(result.get("mood", ""))[:10],
        "sessions": [
            {
                "chat_type": str(x.get("chat_type") or "")[:10],
                "title": str(x.get("title") or "")[:40],
                "gist": clip(x.get("gist") or "", 90),
            }
            for x in (result.get("sessions") or [])[:8]
            if isinstance(x, dict)
        ],
        "session_count": session_count,
        "reason": reason,
    }
    return data


def _validate(data: dict) -> list[str]:
    """轻量自检（不引入 jsonschema 依赖）。返回问题列表，空 = 合格。"""
    problems = []
    if data.get("v") != CONTRACT_VERSION:
        problems.append(f"v={data.get('v')!r}")
    for key in ("updated_at", "window_hours", "summary", "projects", "mood",
                "sessions", "session_count", "reason"):
        if key not in data:
            problems.append(f"missing:{key}")
    if not isinstance(data.get("projects"), list):
        problems.append("projects-not-list")
    elif len(data["projects"]) > 3:
        problems.append("projects>3")
    if not isinstance(data.get("sessions"), list):
        problems.append("sessions-not-list")
    elif len(data["sessions"]) > 8:
        problems.append("sessions>8")
    else:
        for i, s in enumerate(data["sessions"]):
            if not isinstance(s, dict) or set(s) != {"chat_type", "title", "gist"}:
                problems.append(f"sessions[{i}]-shape")
    if not isinstance(data.get("session_count"), int):
        problems.append("session_count-not-int")
    return problems


def validate(data: dict) -> list[str]:
    return _validate(data)
