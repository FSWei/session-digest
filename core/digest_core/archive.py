"""总归档（archive.jsonl）：追加、去重、历史迁移、按天裁旧。

落盘顺序约定（原实现的核心不变量，不许改）：
  先 append 到 archive.jsonl（总归档）成功，才允许原子覆盖 digest.json。
归档失败则本轮作废，快照保持旧值——绝不出现「快照更新了但历史没留」。
"""

from __future__ import annotations

import difflib
import json
import os
from datetime import datetime, timedelta
from pathlib import Path

# 判断「同一份摘要」的字段集合
DEDUPE_KEYS = ("summary", "projects", "sessions", "session_count")


def _read_json_lines(path: Path) -> list[str]:
    try:
        return [l for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]
    except Exception:
        return []


def last_record(archive: Path, history: Path) -> dict | None:
    """取最近一条归档记录（全局单文件，跨天天然可见）。"""
    try:
        if archive.exists():
            for line in reversed(_read_json_lines(archive)[-200:]):
                try:
                    return json.loads(line)
                except Exception:
                    continue
            return None
        # 兼容旧的分天归档（迁移前）
        for path in sorted(Path(history).glob("*.jsonl"), reverse=True):
            for line in reversed(_read_json_lines(path)[-200:]):
                try:
                    return json.loads(line)
                except Exception:
                    continue
    except Exception:
        pass
    return None


def migrate(archive: Path, history: Path, log) -> None:
    """把 history/*.jsonl 里比总归档更新的记录补进来（首次=全量迁移，之后=增量补齐）。

    这样重启前旧代码写进分天文件的记录不会丢，也不会重复写入。
    """
    try:
        history = Path(history)
        if not history.exists():
            return
        last_ts = ""
        if archive.exists():
            prev = last_record(archive, history) or {}
            last_ts = str(prev.get("updated_at", ""))
        recs = []
        for path in sorted(history.glob("*.jsonl")):
            for line in _read_json_lines(path):
                try:
                    ts = str(json.loads(line).get("updated_at", ""))
                except Exception:
                    continue
                if ts > last_ts:
                    recs.append(line)
        if not recs:
            return
        recs.sort(key=lambda l: str(json.loads(l).get("updated_at", "")))
        archive.parent.mkdir(parents=True, exist_ok=True)
        with open(archive, "a", encoding="utf-8") as f:
            f.write("\n".join(recs) + "\n")
        log(f"archive-migrated records={len(recs)}")
    except Exception as e:
        log(f"archive-migrate-failed {type(e).__name__}: {e}")


def append(archive: Path, history: Path, cfg: dict, data: dict, log) -> bool:
    """总归档追加。返回 True = 已落盘（或判定为重复、无需落盘）。"""
    try:
        if not cfg.get("history_enabled", True):
            return True
        archive = Path(archive)
        archive.parent.mkdir(parents=True, exist_ok=True)
        prev = last_record(archive, history)
        if prev:
            if all(prev.get(k) == data.get(k) for k in DEDUPE_KEYS):
                log("archive-skip dup=exact")
                return True
            a = (prev.get("summary") or "").strip()
            b = (data.get("summary") or "").strip()
            if a and b:
                ratio = difflib.SequenceMatcher(None, a, b).ratio()
                limit = float(cfg.get("dedupe_ratio", 0.75))
                if ratio >= limit:
                    log(f"archive-skip dup=similar ratio={ratio:.2f}")
                    return True
        rec = json.dumps(data, ensure_ascii=False)
        with open(archive, "a", encoding="utf-8") as f:
            f.write(rec + "\n")
            f.flush()
            os.fsync(f.fileno())
        return True
    except Exception as e:
        log(f"archive-failed {type(e).__name__}: {e}")
        return False


def prune(archive: Path, cfg: dict, log, now: datetime | None = None) -> None:
    """archive_keep_days>0 时按 updated_at 清掉总归档里的老记录；0 = 永久保留。"""
    try:
        days = float(cfg.get("archive_keep_days", 0))
        archive = Path(archive)
        if days <= 0 or not archive.exists():
            return
        cutoff = ((now or datetime.now()) - timedelta(days=days)).isoformat(timespec="seconds")
        kept, dropped = [], 0
        for line in _read_json_lines(archive):
            try:
                if str(json.loads(line).get("updated_at", "")) < cutoff:
                    dropped += 1
                    continue
            except Exception:
                pass
            kept.append(line)
        if dropped:
            tmp = archive.with_suffix(".jsonl.tmp")
            tmp.write_text("\n".join(kept) + ("\n" if kept else ""), "utf-8")
            os.replace(tmp, archive)
            log(f"archive-pruned dropped={dropped}")
    except Exception as e:
        log(f"archive-prune-failed {type(e).__name__}: {e}")
