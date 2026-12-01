"""原子落盘与读取快照。

原实现：写 `digest.json.tmp` → `os.replace`。保持——半截文件会被只读消费方读到。
"""

from __future__ import annotations

import json
import os
from pathlib import Path


def write_snapshot(out: Path, data: dict) -> None:
    out = Path(out)
    tmp = out.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), "utf-8")
    os.replace(tmp, out)


def read_snapshot(out: Path) -> dict | None:
    try:
        return json.loads(Path(out).read_text(encoding="utf-8"))
    except Exception:
        return None


def read_archive_lines(archive: Path) -> list[str]:
    try:
        return [l for l in Path(archive).read_text(encoding="utf-8").splitlines() if l.strip()]
    except Exception:
        return []
