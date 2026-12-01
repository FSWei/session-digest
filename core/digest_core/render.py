"""人读输出：命令回显。

`/session-digest` 的 view / history / help / now 文案原样保留——用户在两端看到的
必须是同一段文字，这是双端一致性的可见部分。
"""

from __future__ import annotations

import json
from pathlib import Path

from .store import read_archive_lines, read_snapshot

HELP = """跨会话摘要
/session-digest view [N]   查看当前摘要全文（只读，不重跑）
/session-digest history [N] 查看 rollover 历史摘要（默认 10 条）
/session-digest now        立即重新生成摘要（会覆盖 digest.json）
/session-digest help       本说明"""


def render_view(out: Path) -> str:
    """只读查看当前摘要全文（不重跑、不改文件）。"""
    data = read_snapshot(out)
    if data is None:
        return "还没有摘要文件（digest.json 不存在）。"
    lines = [
        f"📄 当前摘要 · 更新于 {str(data.get('updated_at', '')).replace('T', ' ')}",
        f"窗口 {data.get('window_hours')}h ｜ 会话 {data.get('session_count', 0)} ｜ "
        f"触发 {data.get('reason', '')}",
        "",
        f"摘要：{data.get('summary') or '（空）'}",
        "项目：" + ("、".join(data.get("projects") or []) or "—"),
        f"状态：{data.get('mood') or '—'}",
    ]
    rows = data.get("sessions")
    if isinstance(rows, list) and rows:
        lines.append("")
        lines.append("会话明细：")
        for i, s in enumerate(rows, 1):
            if not isinstance(s, dict):
                continue
            lines.append(f"{i}. [{s.get('chat_type', '')}] {s.get('title', '')}")
            if s.get("gist"):
                lines.append(f"   {s['gist']}")
    return "\n".join(lines)


def render_history(raw_args: str, archive: Path, history: Path) -> str:
    """只读查看 rollover 归档（最近 N 条，默认 10）。"""
    arg = (raw_args or "").strip()
    n = int(arg) if arg.isdigit() else 10
    n = max(1, min(100, n))
    archive, history = Path(archive), Path(history)
    if not archive.exists() and not history.exists():
        return "还没有历史归档（archive.jsonl 不存在）。"
    lines_src = read_archive_lines(archive)
    if not lines_src:
        for p in sorted(history.glob("*.jsonl")):
            lines_src.extend(read_archive_lines(p))
    if not lines_src:
        return "历史归档为空。"
    recs = []
    for line in lines_src:
        try:
            recs.append(json.loads(line))
        except Exception:
            continue
    lines = [f"🗂 历史摘要 {len(recs)} 条（最近 {min(n, len(recs))} 条）"]
    for r in recs[-n:]:
        ts = str(r.get("updated_at", "")).replace("T", " ")
        lines.append(f"· {ts} ｜ {r.get('session_count', 0)} 会话 ｜ {r.get('summary') or '（空）'}")
    return "\n".join(lines)


def render_now(data: dict) -> str:
    """`/session-digest now` 成功后的回显。"""
    return (
        f"最近 {data.get('window_hours')}h：{data.get('summary') or '无明显动向'}\n"
        f"项目：{', '.join(data.get('projects') or []) or '—'}"
    )
