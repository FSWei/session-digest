#!/usr/bin/env python3
"""Hermes 适配器测试（无宿主依赖）。

覆盖：py_compile、profile 定位、只读 SQL 取数（用合成 state.db）、命令文案、
register() 注册面（fake ctx）。

用法：
    python tests/test_hermes_adapter.py
"""

from __future__ import annotations

import importlib.util
import os
import py_compile
import shutil
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
ADAPTER = REPO / "adapters" / "hermes" / "__init__.py"
FIXTURES = REPO / "tests" / "fixtures"

# 适配器 import 时会建 state/logs 目录：先指到临时目录，绝不碰仓库
_TMP_HOME = Path(tempfile.mkdtemp(prefix="session-digest-hermes-home-"))
os.environ["SESSION_DIGEST_HOME"] = str(_TMP_HOME)
sys.path.insert(0, str(REPO / "core"))


def load_adapter():
    spec = importlib.util.spec_from_file_location("hermes_adapter_under_test", ADAPTER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TestCompile(unittest.TestCase):
    def test_py_compile(self):
        cache = _TMP_HOME / "pycache"
        cache.mkdir(parents=True, exist_ok=True)
        py_compile.compile(str(ADAPTER), cfile=str(cache / "adapter.pyc"), doraise=True)


class TestCollect(unittest.TestCase):
    """用合成 state.db 验证只读 SQL：窗口、排除、条数、hidden、cron 过滤。"""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="session-digest-db-"))
        self.db = self.dir / "state.db"
        now = time.time()
        con = sqlite3.connect(self.db)
        con.executescript(
            """
            CREATE TABLE sessions (
                id TEXT PRIMARY KEY, chat_id TEXT, chat_type TEXT, title TEXT,
                last_activity_at REAL, hidden INTEGER DEFAULT 0, source TEXT
            );
            CREATE TABLE messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, role TEXT,
                content TEXT, timestamp REAL
            );
            """
        )
        rows = [
            ("s1", "dm-a", "dm", "活跃会话", now - 600, 0, "feishu"),
            ("s2", "group-b", "group", "群聊会话", now - 3600, 0, "feishu"),
            ("s3", "dm-a", "dm", "窗口外", now - 40 * 3600, 0, "feishu"),
            ("s4", "excluded", "group", "排除名单", now - 100, 0, "feishu"),
            ("s5", "dm-a", "dm", "隐藏会话", now - 100, 1, "feishu"),
            ("s6", "dm-a", "dm", "cron 会话", now - 100, 0, "cron"),
            ("s7", "dm-a", "dm", "没有消息", now - 100, 0, "feishu"),
        ]
        con.executemany("INSERT INTO sessions VALUES (?,?,?,?,?,?,?)", rows)
        msgs = [
            ("s1", "user", "把插件拆成 core 加两个适配器", now - 590),
            ("s1", "user", "先实测 DSH 会话存储再写代码", now - 580),
            ("s1", "assistant", "好的，我先看源码。", now - 570),
            ("s2", "user", "明天调小车 PID", now - 3500),
            ("s3", "user", "旧会话内容", now - 40 * 3600),
            ("s4", "user", "被排除的内容", now - 90),
            ("s5", "user", "隐藏会话内容", now - 90),
            ("s6", "user", "cron 内容", now - 90),
            ("s1", "user", "x", now - 560),
        ]
        con.executemany("INSERT INTO messages (session_id, role, content, timestamp) VALUES (?,?,?,?)", msgs)
        con.commit()
        con.close()
        self.adapter = load_adapter()

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def _collect(self, **overrides):
        cfg = {**self.adapter.CORE.config.DEFAULTS, "exclude_chat_ids": ["excluded"], **overrides}
        return self.adapter._collect(cfg, db_path=self.db)

    def test_contract_shape_and_filters(self):
        payload = self._collect()
        self.assertEqual(payload["v"], 1)
        self.assertEqual(payload["source"]["host"], "hermes")
        ids = [s["session_id"] for s in payload["sessions"]]
        # s3 窗口外、s4 排除、s5 hidden、s6 cron、s7 无消息
        self.assertEqual(ids, ["s1", "s2"])
        self.assertEqual(payload["session_count"], 2)

    def test_only_user_messages_and_order(self):
        payload = self._collect()
        s1 = payload["sessions"][0]
        self.assertEqual(s1["user_texts"], ["把插件拆成 core 加两个适配器", "先实测 DSH 会话存储再写代码"])
        # 单字符消息被 length(trim(content))>1 过滤
        self.assertNotIn("x", s1["user_texts"])

    def test_per_session_limit_takes_tail(self):
        payload = self._collect(max_messages_per_session=1)
        self.assertEqual(payload["sessions"][0]["user_texts"], ["先实测 DSH 会话存储再写代码"])

    def test_window_zero_returns_empty(self):
        payload = self._collect(window_hours=0.001)
        self.assertEqual(payload["sessions"], [])
        self.assertEqual(payload["session_count"], 0)

    def test_missing_db_is_empty_not_crash(self):
        payload = self.adapter._collect(self.adapter.CORE.config.DEFAULTS, db_path=self.dir / "nope.db")
        self.assertEqual(payload["sessions"], [])

    def test_collect_output_passes_core_contract(self):
        payload = self._collect()
        payload.pop("source_url", None)
        self.adapter.CORE.transcript.validate(payload)


class TestCommands(unittest.TestCase):
    def setUp(self):
        self.adapter = load_adapter()
        self.adapter.PATHS.state.mkdir(parents=True, exist_ok=True)

    def test_help(self):
        text = self.adapter._cmd_session_digest("help")
        self.assertIn("/session-digest view", text)
        self.assertIn("/session-digest history", text)

    def test_view_missing_file(self):
        try:
            self.adapter.PATHS.out.unlink()
        except FileNotFoundError:
            pass
        self.assertIn("还没有摘要文件", self.adapter._cmd_session_digest("view"))

    def test_unknown_subcommand(self):
        text = self.adapter._cmd_session_digest("bogus")
        self.assertIn("未知子命令：bogus", text)

    def test_now_without_ctx(self):
        self.adapter._ctx_ref["ctx"] = None
        self.assertIn("插件尚未就绪", self.adapter._cmd_session_digest("now"))


class TestRegister(unittest.TestCase):
    def test_register_wires_hook_and_command(self):
        adapter = load_adapter()
        calls = {"hooks": [], "commands": [], "unload": 0}

        class FakeCtx:
            def register_hook(self, name, fn):
                calls["hooks"].append((name, fn))

            def register_command(self, name, fn, **kwargs):
                calls["commands"].append((name, fn, kwargs))

            def on_unload(self, fn):
                calls["unload"] += 1

        adapter.register(FakeCtx())
        self.assertEqual(calls["hooks"][0][0], "on_session_end")
        self.assertTrue(callable(calls["hooks"][0][1]))
        self.assertEqual(calls["commands"][0][0], "session-digest")
        self.assertEqual(calls["commands"][0][2]["args_hint"], "<view|history|now|help>")
        self.assertEqual(calls["unload"], 1)
        self.assertIsNotNone(adapter._ctx_ref["ctx"])

    def test_on_session_end_never_raises(self):
        adapter = load_adapter()
        adapter._ctx_ref["ctx"] = object()
        # 没有真 ctx.llm，也要静默返回而不是抛
        self.assertIsNone(adapter._on_session_end(foo="bar"))
        adapter._ctx_ref["ctx"] = None
        self.assertIsNone(adapter._on_session_end())


class TestPluginManifest(unittest.TestCase):
    def test_yaml_declares_hook(self):
        text = (REPO / "adapters" / "hermes" / "plugin.yaml").read_text(encoding="utf-8")
        self.assertIn("name: session-digest", text)
        self.assertIn("on_session_end", text)


def main() -> int:
    try:
        suite = unittest.defaultTestLoader.loadTestsFromModule(sys.modules[__name__])
        result = unittest.TextTestRunner(verbosity=2, stream=sys.stdout).run(suite)
        print(f"\n{'=' * 60}")
        print(f"ran={result.testsRun} failures={len(result.failures)} errors={len(result.errors)}")
        print(f"{'=' * 60}")
        return 0 if result.wasSuccessful() else 1
    finally:
        shutil.rmtree(_TMP_HOME, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
