"""配置：默认值 + mtime 缓存重载。

与原 session-digest 插件的 `DEFAULTS` / `_cfg()` 语义一致：
文件改了就重读，读坏了就退回上一次的值，绝不因为配置报错中断摘要。
"""

from __future__ import annotations

import json
from pathlib import Path

DEFAULTS = {
    "enabled": True,
    "window_hours": 6,
    "interval_minutes": 30,
    "timer_min_gap_minutes": 5,
    "exclude_chat_ids": [],
    "max_sessions": 8,
    "max_messages_per_session": 12,
    "history_enabled": True,
    "history_keep_days": 90,
    "dedupe_ratio": 0.75,
    "archive_keep_days": 0,
}


class ConfigFile:
    """带 mtime 缓存的 config.json 读取器。"""

    def __init__(self, path: Path, defaults: dict | None = None):
        self.path = Path(path)
        self.defaults = dict(DEFAULTS if defaults is None else defaults)
        self._mtime = 0.0
        self._cfg = dict(self.defaults)

    def load(self) -> dict:
        try:
            m = self.path.stat().st_mtime
            if m != self._mtime:
                self._mtime = m
                self._cfg = {**self.defaults, **json.loads(self.path.read_text("utf-8"))}
        except Exception:
            pass
        return self._cfg

    # 允许测试与 CLI 直接注入配置（跳过文件）
    def set(self, cfg: dict) -> None:
        self._cfg = {**self.defaults, **(cfg or {})}
        self._mtime = float("inf")
