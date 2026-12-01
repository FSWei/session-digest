"""单实例锁与去抖。

原插件直接用 `fcntl.flock`（POSIX）。core 要能给两个宿主用，其中 DSH 在 Windows
上跑，因此这里保留 flock 语义，但按平台降级：

1. POSIX  → `fcntl.flock(LOCK_EX | LOCK_NB)`（与原实现字节一致）
2. Windows → `msvcrt.locking(LK_NBLCK, 1)`（同样进程级互斥）
3. 两者都不可用 → 独占创建 `<path>.claim`，写入 pid+时间；超过 10 分钟视为陈旧可抢

任何一步失败都返回 False，由调用方 fail-open 跳过本轮——摘要不是关键路径，
宁可少跑一次，也不要把调度线程卡死。
"""

from __future__ import annotations

import os
import time
from contextlib import contextmanager
from pathlib import Path

try:  # POSIX
    import fcntl  # type: ignore
except Exception:  # pragma: no cover - Windows
    fcntl = None

try:  # Windows
    import msvcrt  # type: ignore
except Exception:  # pragma: no cover - POSIX
    msvcrt = None


LOCK_TIMEOUT_SECONDS = 600


def _try_lock(fh) -> bool:
    """对已打开的句柄加非阻塞排他锁。"""
    try:
        if fcntl is not None:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        if msvcrt is not None:
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            return True
    except Exception:
        return False
    return False


def _unlock(fh) -> None:
    try:
        if fcntl is not None:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        elif msvcrt is not None:
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
    except Exception:
        pass


def acquire_persistent(path: Path, handles: dict) -> bool:
    """拿一把常驻锁（句柄保持打开，锁随进程存活）。已持有则直接返回 True。"""
    key = str(path)
    if key in handles:
        return True
    claim = Path(str(path) + ".claim")
    try:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        fh = open(path, "a+")
    except Exception:
        return _claim_file(claim, handles, key) if fcntl is None and msvcrt is None else False
    if _try_lock(fh):
        handles[key] = fh
        return True
    try:
        fh.close()
    except Exception:
        pass
    # 有 flock/msvcrt 时，"锁被别的进程持有"就是应该跳过，
    # 不能再退化成 claim 文件（否则每个 CLI 短进程都会抢到 timer-owner，见 2026-12-01 实机日志）。
    if fcntl is not None or msvcrt is not None:
        return False
    return _claim_file(claim, handles, key)


def _claim_file(claim: Path, handles: dict, key: str) -> bool:
    """没有 flock/msvcrt 时的兜底：独占创建 claim 文件。"""
    try:
        claim.parent.mkdir(parents=True, exist_ok=True)
        try:
            age = time.time() - claim.stat().st_mtime
            if age > LOCK_TIMEOUT_SECONDS:
                claim.unlink(missing_ok=True)
        except FileNotFoundError:
            pass
        fd = os.open(claim, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(f"{os.getpid()} {time.time():.0f}\n")
        handles[key] = claim  # 释放标记
        return True
    except Exception:
        return False


def release_persistent(path: Path, handles: dict) -> None:
    key = str(path)
    holder = handles.pop(key, None)
    if holder is None:
        return
    if isinstance(holder, Path):
        try:
            holder.unlink(missing_ok=True)
        except Exception:
            pass
        return
    try:
        _unlock(holder)
        holder.close()
    except Exception:
        pass


@contextmanager
def run_guard(path: Path):
    """摘要生成的跨进程互斥：拿不到锁说明别的实例正在跑，直接跳过。"""
    fh = None
    locked = False
    if fcntl is not None or msvcrt is not None:
        try:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            fh = open(path, "a+")
            locked = _try_lock(fh)
        except Exception:
            locked = False
    if not locked:
        if fh is not None:
            try:
                fh.close()
            except Exception:
                pass
        # 有 flock/msvcrt 时，拿不到就是"别的实例正在跑"，应跳过；
        # 只有两种原语都不可用时才退回 claim 文件（2026-12-01 修复）。
        if fcntl is not None or msvcrt is not None:
            yield False
            return
        # 兜底：claim 文件
        claim = Path(str(path) + ".run")
        try:
            claim.parent.mkdir(parents=True, exist_ok=True)
            try:
                if time.time() - claim.stat().st_mtime > LOCK_TIMEOUT_SECONDS:
                    claim.unlink(missing_ok=True)
            except FileNotFoundError:
                pass
            fd = os.open(claim, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.close(fd)
            try:
                yield True
            finally:
                try:
                    claim.unlink(missing_ok=True)
                except Exception:
                    pass
        except Exception:
            yield False
        return
    try:
        yield True
    finally:
        try:
            _unlock(fh)
            fh.close()
        except Exception:
            pass


def recent_run(lastrun: Path, seconds: float = 600) -> bool:
    """跨进程去抖：最近 N 秒内已经跑过就返回 True。"""
    try:
        return (time.time() - Path(lastrun).stat().st_mtime) < seconds
    except Exception:
        return False


def mark_run(lastrun: Path) -> None:
    try:
        Path(lastrun).write_text(str(time.time()), "utf-8")
    except Exception:
        pass
