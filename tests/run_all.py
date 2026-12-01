#!/usr/bin/env python3
"""一条命令跑完全部测试（CI / 交付验收用）。

    python tests/run_all.py

顺序：core 行为测试 → Hermes 适配器测试 → DSH 适配器（node --check + node --test）。
任何一步失败即返回非 0。stdout 直接透传，便于贴进 tests/RESULTS.md。
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def run(title: str, cmd: list[str], cwd: Path | None = None) -> bool:
    bar = "=" * 72
    print(f"\n{bar}\n$ {' '.join(cmd)}   (cwd={cwd or REPO})\n{bar}")
    proc = subprocess.run(cmd, cwd=str(cwd or REPO))
    ok = proc.returncode == 0
    print(f"--> {title}: {'PASS' if ok else 'FAIL'} (exit={proc.returncode})")
    return ok


def main() -> int:
    node = shutil.which("node")
    steps: list[tuple[str, list[str], Path | None]] = [
        ("core 行为测试（窗口/解析/归档/锁/契约/一致性向量）", [sys.executable, "tests/run_core_tests.py"], None),
        ("Hermes 适配器（py_compile + fake ctx + 合成 state.db）", [sys.executable, "tests/test_hermes_adapter.py"], None),
    ]
    if node:
        dsh = REPO / "adapters" / "dsh"
        checks = ["index.js", "lib/digest-run.js", "lib/dsh-sessions.js", "lib/zstd-frames.js",
                  "lib/core-bridge.js", "lib/llm.js", "lib/config.js", "bin/digest-once.mjs"]
        for rel in checks:
            steps.append((f"node --check {rel}", [node, "--check", rel], dsh))
        steps.append(("DSH 适配器测试（node --test）", [node, "--test", "test/fake-ctx.test.mjs"], dsh))
    else:
        print("!! 跳过 DSH 测试：找不到 node（需要 >= 22.15 才有 zstd 内建支持）", file=sys.stderr)

    results = []
    for title, cmd, cwd in steps:
        results.append((title, run(title, cmd, cwd)))

    print(f"\n{'=' * 72}\n汇总\n{'=' * 72}")
    for title, ok in results:
        print(f"  [{'PASS' if ok else 'FAIL'}] {title}")
    return 0 if all(ok for _, ok in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
