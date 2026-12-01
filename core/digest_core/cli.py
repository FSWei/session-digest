"""core 的命令行门面。

为什么要有 CLI：DSH 适配器是 JS，不能 import Python 模块。两端共用 core 的唯一
干净做法就是「JS 负责读会话与调 LLM，Python 负责策略与落盘」，中间用文件契约。

子命令（全部输出单行 JSON 到 stdout，除 view/history/help 输出人读文本）：
  claim    占位去抖：最近 N 分钟跑过就返回 debounced
  prepare  读 transcript → 输出 LLM 请求计划（messages / session_count）
  finish   读 plan + 模型原始输出 → 解析/归一化/归档/写快照
  run      一进程跑完：--llm external（外部 OpenAI 兼容 API）或 --llm-cmd <命令>
  view     渲染当前 digest.json（只读）
  history  渲染 archive.jsonl 最近 N 条（只读）
  help     打印帮助文本
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

from . import __version__
from . import config as config_mod
from . import llm_external
from . import pipeline
from . import render


def default_home(explicit: str | None = None) -> Path:
    if explicit:
        return Path(explicit)
    env = os.environ.get("SESSION_DIGEST_HOME")
    if env:
        return Path(env)
    return Path.home() / ".session-digest"


def _read_json(path: str) -> dict:
    raw = sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")
    return json.loads(raw)


def _emit(obj) -> int:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    return 0 if obj.get("ok") else 1


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="session-digest", description="session-digest core CLI")
    p.add_argument("--version", action="version", version=f"session-digest-core {__version__}")
    p.add_argument("--home", help="数据根目录（默认 $SESSION_DIGEST_HOME 或 ~/.session-digest）")
    p.add_argument("--config", help="config.json 路径（默认 <home>/config.json）")
    sub = p.add_subparsers(dest="cmd", required=True)

    claim = sub.add_parser("claim", help="占位去抖")
    claim.add_argument("--min-gap-minutes", type=float, default=5.0)

    prep = sub.add_parser("prepare", help="transcript → LLM 请求计划")
    prep.add_argument("--transcript", required=True, help="transcript JSON 路径，- 表示 stdin")
    prep.add_argument("--reason", default="cron")
    prep.add_argument(
        "--claim-gap-minutes",
        type=float,
        default=None,
        help=">0 时先做占位去抖：窗口内跑过就直接返回 debounced，省一次 LLM 花费",
    )

    fin = sub.add_parser("finish", help="plan + 模型输出 → 落盘")
    fin.add_argument("--plan", required=True, help="prepare 输出（JSON 文件）")
    fin.add_argument("--raw", required=True, help="模型原始输出文本文件，- 表示 stdin")

    run = sub.add_parser("run", help="一进程跑完（需要外部 LLM）")
    run.add_argument("--transcript", required=True)
    run.add_argument("--reason", default="cron")
    run.add_argument("--llm", choices=["external"], default="external")
    run.add_argument("--llm-cmd", help="读 stdin messages JSON、写 stdout 文本的命令")

    view = sub.add_parser("view", help="渲染当前摘要（只读）")
    view.add_argument("--json", action="store_true", help="改为输出原始 JSON")

    hist = sub.add_parser("history", help="渲染历史归档（只读）")
    hist.add_argument("n", nargs="?", default="10")
    hist.add_argument("--json", action="store_true")

    sub.add_parser("help", help="打印帮助文本")
    return p


def _config(paths: pipeline.Paths, explicit: str | None) -> dict:
    path = Path(explicit) if explicit else paths.config
    cf = config_mod.ConfigFile(path)
    return cf.load()


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    paths = pipeline.Paths.under(default_home(args.home)).ensure()
    cfg = _config(paths, args.config)
    log = pipeline.make_logger(paths)

    if args.cmd == "help":
        print(render.HELP)
        return 0
    if args.cmd == "view":
        if args.json:
            from .store import read_snapshot

            data = read_snapshot(paths.out)
            return _emit({"ok": data is not None, "data": data})
        print(render.render_view(paths.out))
        return 0
    if args.cmd == "history":
        if args.json:
            lines = [l for l in _safe_lines(paths.archive)]
            recs = []
            for line in lines:
                try:
                    recs.append(json.loads(line))
                except Exception:
                    continue
            return _emit({"ok": True, "records": recs[-int(args.n) if str(args.n).isdigit() else -10:]})
        print(render.render_history(args.n, paths.archive, paths.history))
        return 0
    if args.cmd == "claim":
        return _emit(pipeline.claim(paths, cfg, float(args.min_gap_minutes) * 60, log=log))
    if args.cmd == "prepare":
        if args.claim_gap_minutes is not None:
            claimed = pipeline.claim(paths, cfg, float(args.claim_gap_minutes) * 60, log=log)
            if not claimed.get("ok"):
                return _emit(claimed)
        payload = _read_json(args.transcript)
        return _emit(pipeline.prepare(paths, cfg, payload, reason=args.reason, log=log))
    if args.cmd == "finish":
        plan = _read_json(args.plan)
        raw = sys.stdin.read() if args.raw == "-" else Path(args.raw).read_text(encoding="utf-8")
        return _emit(pipeline.finish(paths, cfg, plan, raw, log=log))
    if args.cmd == "run":
        payload = _read_json(args.transcript)
        summarize = _summarizer(args, log)
        return _emit(pipeline.guarded(paths, cfg, payload, summarize, reason=args.reason, log=log))
    return 2


def _summarizer(args, log):
    if args.llm_cmd:
        cmd = args.llm_cmd

        def summarize(messages, attempt: int = 0) -> str:
            proc = subprocess.run(
                cmd,
                shell=True,
                input=json.dumps(messages, ensure_ascii=False),
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=180,
            )
            if proc.returncode != 0:
                raise RuntimeError(f"llm-cmd 退出码 {proc.returncode}: {proc.stderr[:300]}")
            return proc.stdout

        return summarize
    settings = llm_external.resolve_settings()
    log(f"llm external base={settings['base_url']} model={settings['model']} verified={settings['verified']}")
    return llm_external.make_summarizer(settings)


def _safe_lines(path: Path) -> list[str]:
    try:
        return [l for l in Path(path).read_text(encoding="utf-8").splitlines() if l.strip()]
    except Exception:
        return []


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
