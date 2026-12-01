#!/usr/bin/env python3
"""CLI 端到端演示（可复现，用于 tests/RESULTS.md 与人工验收）。

跑一遍 DSH 适配器实际使用的三段式：prepare → (外部"模型") → finish，
再 view / history / claim 去抖。全程在临时目录里，不碰任何真实数据。

    python tests/demo_cli.py
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
CLI = REPO / "core" / "bin" / "digest_cli.py"
FIXTURES = REPO / "tests" / "fixtures"
NOW = 1796129000


def sh(cmd: list[str], stdin: str | None = None) -> tuple[int, str]:
    proc = subprocess.run(cmd, input=stdin, capture_output=True, text=True, encoding="utf-8")
    return proc.returncode, (proc.stdout or "").rstrip()


def main() -> int:
    home = Path(tempfile.mkdtemp(prefix="session-digest-cli-demo-"))
    try:
        # 阈值只来自 core 的 config.json（两端共用同一份真值）
        (home / "config.json").write_text(
            json.dumps({"window_hours": 6, "exclude_chat_ids": ["oc_excluded"]}, ensure_ascii=False),
            encoding="utf-8",
        )
        rows = json.loads((FIXTURES / "hermes_rows.json").read_text(encoding="utf-8"))
        sessions = [
            {
                "session_id": r["session_id"],
                "chat_id": r["chat_id"],
                "chat_type": r["chat_type"],
                "title": r["title"],
                "last_at": NOW - r["last_at_offset"],
                "user_texts": r["user_texts"],
            }
            for r in rows["source_rows"]
        ]
        transcript = {
            "v": 1,
            "source": {"host": "hermes", "profile": "demo"},
            "session_count": len(sessions),
            "sessions": sessions,
        }
        transcript_path = home / "transcript.json"
        transcript_path.write_text(json.dumps(transcript, ensure_ascii=False), encoding="utf-8")
        raw = (FIXTURES / "llm_raw_fenced.txt").read_text(encoding="utf-8")

        print("### 1) prepare（DSH 适配器这样拿请求计划）")
        print(f"$ python core/bin/digest_cli.py --home <tmp> prepare --transcript transcript.json "
              f"--reason cron --claim-gap-minutes 5")
        rc, out = sh([sys.executable, str(CLI), "--home", str(home), "prepare",
                      "--transcript", str(transcript_path), "--reason", "cron",
                      "--claim-gap-minutes", "5"])
        plan = json.loads(out)
        plan_path = home / "plan.json"
        plan_path.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
        print(f"exit={rc}  ok={plan['ok']}  session_count={plan.get('session_count')}  "
              f"messages={len(plan.get('messages', []))}  retry_messages={len(plan.get('retry_messages', []))}")
        print(f"  system 首行: {plan['messages'][0]['content'].splitlines()[0]}")
        print(f"  user 载荷首 60 字: {plan['messages'][1]['content'][:60]}...")
        print()

        print("### 2) 第二次 prepare：去抖命中（不花 LLM 调用）")
        rc, out = sh([sys.executable, str(CLI), "--home", str(home), "prepare",
                      "--transcript", str(transcript_path), "--reason", "cron",
                      "--claim-gap-minutes", "5"])
        print(f"$ 同上  →  exit={rc}  {out}")
        print()

        print("### 3) finish（模型原始输出 → 归档 + 快照）")
        rc, out = sh([sys.executable, str(CLI), "--home", str(home), "finish",
                      "--plan", str(plan_path), "--raw", "-"], stdin=raw)
        result = json.loads(out)
        data = result["data"]
        print(f"$ python core/bin/digest_cli.py --home <tmp> finish --plan plan.json --raw -   (stdin=带 ```json 围栏的输出)")
        print(f"exit={rc}  ok={result['ok']}  v={data['v']}  reason={data['reason']}  "
              f"session_count={data['session_count']}")
        print(f"  summary: {data['summary']}")
        print(f"  projects: {data['projects']}  mood={data['mood']}")
        print(f"  sessions: {json.dumps(data['sessions'], ensure_ascii=False)}")
        print()

        print("### 4) view（只读渲染，两端口径一致）")
        rc, out = sh([sys.executable, str(CLI), "--home", str(home), "view"])
        print(f"$ python core/bin/digest_cli.py --home <tmp> view")
        print(out)
        print()

        print("### 5) history（append-only 归档）")
        rc, out = sh([sys.executable, str(CLI), "--home", str(home), "history", "10"])
        print(f"$ python core/bin/digest_cli.py --home <tmp> history 10")
        print(out)
        print()

        print("### 6) 落盘文件")
        for name in sorted(p.relative_to(home).as_posix() for p in home.rglob("*") if p.is_file()):
            print(f"  {name}  ({home.joinpath(name).stat().st_size} B)")
        return 0
    finally:
        shutil.rmtree(home, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
