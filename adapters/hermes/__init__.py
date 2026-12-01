"""session-digest · Hermes 适配器（薄壳）。

职责只有四件，全部规则都在 `core/digest_core` 里：
  1. 定位本 profile（插件位置反推，**不用 HERMES_HOME 拼**）；
  2. 只读 `state.db`：取窗口内的会话 + 每个会话最近几条用户消息；
  3. 把 `ctx.llm.complete` 包成 core 要的 `summarize(messages, attempt)` 回调；
  4. 注册 hook / 定时线程 / 命令。

与原单文件插件的行为对齐点（不许漂移）：
  - `on_session_end` 实际是「每轮结束」，所以两条去抖都要保留（跨进程 last-run 600s
    + 进程内 _last_run 600s）；
  - 定时线程只在抢到常驻锁的进程里跑（网关常驻进程持有锁，cron 子进程跳过）；
  - 后台线程调 LLM 前必须装 profile 密钥作用域，否则 multiplex 网关报
    UnscopedSecretError；
  - 任何异常都不许冒泡进宿主：钩子里只记日志。
"""

from __future__ import annotations

import os
import sqlite3
import sys
import threading
import time
from pathlib import Path

BASE = Path(os.path.abspath(__file__)).parent


def _repo_root() -> Path:
    """仓库根。软链安装时 __file__ 指向 profile 下的符号链接，resolve() 才拿到真身。"""
    env = os.environ.get("SESSION_DIGEST_CORE")
    if env:
        return Path(env).parent.parent
    return Path(__file__).resolve().parents[2]


_REPO = _repo_root()
if str(_REPO / "core") not in sys.path:
    sys.path.insert(0, str(_REPO / "core"))

import digest_core  # noqa: E402
from digest_core import pipeline, render  # noqa: E402

CORE = digest_core

# 数据根：默认仍是「插件目录下的 state/ 与 logs/」，保证升级前后 digest.json 路径不变。
HOME = Path(os.environ.get("SESSION_DIGEST_HOME") or BASE)
PATHS = pipeline.Paths.under(HOME).ensure()
LOG = pipeline.make_logger(PATHS)
CFG = pipeline.load_config(PATHS)

_stop = threading.Event()
_ctx_ref: dict = {"ctx": None}
_last_run: dict = {"ts": 0.0}
_lock_handles: dict = {}

# 与 core 无关的宿主事实：hook 名与命令名
HOOK_SESSION_END = "on_session_end"
COMMAND = "session-digest"


# --------------------------------------------------------------------------- #
# Hermes 专有：profile 定位、密钥作用域、LLM 回调
# --------------------------------------------------------------------------- #
def _profile_dir() -> Path:
    """用插件自身位置定位 profile 目录（plugins/<name>/ → profiles/<profile>/）。

    软链安装时 BASE 是 profile 内路径（abspath 不解析符号链接），所以优先用它；
    两侧都试一次，谁旁边有 state.db 就是谁。
    """
    candidates = []
    for base in (BASE, Path(__file__).resolve().parent):
        profile = base.parent.parent
        if profile not in candidates:
            candidates.append(profile)
    for profile in candidates:
        try:
            if (profile / "state.db").exists():
                return profile
        except Exception:
            continue
    return candidates[0]


PROFILE = _profile_dir()


from contextlib import contextmanager  # noqa: E402


@contextmanager
def _profile_scope():
    """后台线程里调用 host LLM 前，必须安装当前 profile 的密钥作用域；
    multiplex 网关下没有作用域会报 UnscopedSecretError。"""
    home = PROFILE
    try:
        from hermes_constants import set_hermes_home_override, reset_hermes_home_override
        from agent.secret_scope import build_profile_secret_scope, set_secret_scope, reset_secret_scope

        htok = set_hermes_home_override(str(home))
        secrets = build_profile_secret_scope(home)
        stok = set_secret_scope(secrets, profile_home=str(home))
        try:
            yield
        finally:
            reset_secret_scope(stok)
            reset_hermes_home_override(htok)
    except Exception:
        # 旧版本没有这些 API 时直接执行（不会更糟）
        yield


def _db_path() -> Path:
    return PROFILE / "state.db"


def _collect(cfg: dict, db_path: Path | None = None) -> dict:
    """只读 state.db，产出 transcript 契约（v1）。窗口/条数等阈值全部来自 cfg。

    db_path 只是给测试注入用；生产路径永远是 `_db_path()`。
    """
    db = db_path or _db_path()
    if not db.exists():
        return {"v": 1, "source": {"host": "hermes", "profile": PROFILE.name},
                "session_count": 0, "sessions": []}
    cutoff = time.time() - float(cfg.get("window_hours", 6)) * 3600
    per_session = int(cfg.get("max_messages_per_session", 12))
    max_sessions = int(cfg.get("max_sessions", 8))
    exclude = [str(x) for x in (cfg.get("exclude_chat_ids") or [])]
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=3)
    try:
        con.execute("PRAGMA busy_timeout=3000")
        sessions = con.execute(
            "SELECT id, chat_id, chat_type, title, last_activity_at FROM sessions "
            "WHERE last_activity_at > ? AND hidden=0 AND source != 'cron' "
            "ORDER BY last_activity_at DESC LIMIT ?",
            (cutoff, max_sessions * 3),
        ).fetchall()
        out = []
        for sid, chat_id, chat_type, title, last_at in sessions:
            if chat_id and str(chat_id) in exclude:
                continue
            rows = con.execute(
                "SELECT role, content FROM messages WHERE session_id=? AND role='user' "
                "AND content IS NOT NULL AND length(trim(content))>1 ORDER BY timestamp DESC LIMIT ?",
                (sid, per_session),
            ).fetchall()
            if not rows:
                continue
            texts = [str(r[1])[:200] for r in reversed(rows)]
            out.append({
                "session_id": str(sid),
                "chat_id": str(chat_id) if chat_id is not None else None,
                "chat_type": str(chat_type or "session"),
                "title": str(title or ""),
                "last_at": float(last_at),
                "user_texts": texts,
            })
        return {
            "v": 1,
            "source": {"host": "hermes", "profile": PROFILE.name,
                       "window_hours": cfg.get("window_hours", 6)},
            "session_count": len(out),
            "sessions": out,
        }
    finally:
        con.close()


def _summarize(messages: list[dict], attempt: int = 0) -> str:
    """core 的 summarize 回调：把 messages 交给宿主 LLM，返回原始文本。"""
    ctx = _ctx_ref.get("ctx")
    if ctx is None:
        raise RuntimeError("ctx 尚未就绪")
    with _profile_scope():
        res = ctx.llm.complete(
            messages=messages,
            temperature=0.2 if attempt == 0 else 0.0,
            max_tokens=1200,
            timeout=120,
        )
    return getattr(res, "text", None) or str(res)


def _guarded_payload() -> dict:
    with _profile_scope():
        return _collect(CFG.load())


# --------------------------------------------------------------------------- #
# 触发面：hook / 定时线程 / 命令
# --------------------------------------------------------------------------- #
def run_digest(reason: str = "manual") -> dict:
    """对外入口：core 负责互斥+去抖+归档+快照。"""
    return pipeline.guarded(PATHS, CFG.load(), _guarded_payload(), _summarize,
                            reason=reason, log=LOG)


def _timer_loop() -> None:
    while not _stop.is_set():
        try:
            cfg = CFG.load()
            if cfg.get("enabled", True) and _ctx_ref.get("ctx") is not None:
                gap = float(cfg.get("timer_min_gap_minutes", 5)) * 60
                if pipeline.debounced(PATHS, gap):
                    LOG(f"digest skip=timer-debounce gap<{int(gap)}s")
                else:
                    run_digest(reason="timer")
        except Exception as e:  # noqa: BLE001
            LOG(f"timer-crash {type(e).__name__}: {e}")
        _stop.wait(max(60, int(CFG.load().get("interval_minutes", 30)) * 60))


def _on_session_end(**kwargs):
    try:
        if not CFG.load().get("enabled", True):
            return None
        ctx = _ctx_ref.get("ctx")
        if ctx is None:
            return None
        # on_session_end 实际是「每轮结束」触发，必须去抖（默认 10 分钟）
        if pipeline.debounced(PATHS, 600) or time.time() - _last_run.get("ts", 0) < 600:
            return None
        threading.Thread(target=_safe, daemon=True).start()
    except Exception:  # noqa: BLE001
        return None
    return None


def _safe() -> None:
    try:
        _last_run["ts"] = time.time()
        run_digest(reason="session-end")
    except Exception as e:  # noqa: BLE001
        LOG(f"session-end-crash {type(e).__name__}: {e}")


def _cmd_session_digest(raw_args: str = "") -> str:
    arg = (raw_args or "").strip()
    sub, _, rest = arg.partition(" ")
    sub = sub.lower().strip()
    try:
        if sub in ("view", "show", "current", "cat"):
            return render.render_view(PATHS.out)
        if sub in ("history", "hist", "log"):
            return render.render_history(rest, PATHS.archive, PATHS.history)
        if sub in ("", "now", "run"):
            if _ctx_ref.get("ctx") is None:
                return "插件尚未就绪。"
            result = run_digest(reason="manual")
            if not result.get("ok"):
                return f"摘要失败：{result.get('reason')}"
            return render.render_now(result["data"])
        if sub in ("help", "?"):
            return render.HELP
        return f"未知子命令：{sub}\n\n" + render.HELP
    except Exception as e:  # noqa: BLE001
        return f"摘要失败：{type(e).__name__}"


def register(ctx) -> None:
    _ctx_ref["ctx"] = ctx
    PATHS.ensure()
    # 从旧的分天归档补齐总归档（首次=全量，之后=增量）
    from digest_core import archive as archive_mod

    archive_mod.migrate(PATHS.archive, PATHS.history, LOG)
    ctx.register_hook(HOOK_SESSION_END, _on_session_end)
    ctx.register_command(
        COMMAND,
        _cmd_session_digest,
        description="跨会话摘要：view/history/now/help",
        args_hint="<view|history|now|help>",
    )
    # 单实例：只有抢到锁的进程才跑定时线程（网关常驻进程应持有；cron 子进程会拿不到而跳过）
    if digest_core.lock.acquire_persistent(PATHS.lock, _lock_handles):
        threading.Thread(target=_timer_loop, name="session-digest-timer", daemon=True).start()
        LOG("timer-owner")
    else:
        LOG("timer-skip (lock held elsewhere)")
    try:
        ctx.on_unload(lambda: _stop.set())
    except Exception:
        pass
    LOG(f"registered core={digest_core.__version__} profile={PROFILE.name}")
