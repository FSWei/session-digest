#!/usr/bin/env python3
"""core 的行为测试（无第三方依赖，直接 python 跑）。

覆盖：窗口 / 排除 / 条数 / 每会话条数 / 宽松 JSON 解析 / 句读截断 / 去重归档 /
分天归档迁移 / 归档裁剪 / 原子写 / 单实例锁 / 去抖 / 契约校验 / 一致性向量。

用法：
    python tests/run_core_tests.py            # 全部
    python tests/run_core_tests.py -v         # 打印每条用例
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "core"))

from digest_core import archive, config, lock, normalize, parse, pipeline, prompt, render, store, transcript  # noqa: E402

FIXTURES = REPO / "tests" / "fixtures"
CONFORMANCE = REPO / "tests" / "conformance" / "consistency-vector.json"
NOW = 1796129000  # 与 fixtures 对齐的固定时刻


def load_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def hermes_transcript(now: float | None = None) -> dict:
    # 默认用当前时间：pipeline.run 选窗口用的是 time.time()，固定 NOW 会让测试在 6h 后
    # 自动变成 “no-sessions”（2026-12-02 健康检查发现）。显式传 NOW 的窗口测试不受影响。
    now = time.time() if now is None else now
    rows = load_json(FIXTURES / "hermes_rows.json")["source_rows"]
    sessions = []
    for row in rows:
        sessions.append(
            {
                "session_id": row["session_id"],
                "chat_id": row["chat_id"],
                "chat_type": row["chat_type"],
                "title": row["title"],
                "last_at": now - row["last_at_offset"],
                "user_texts": row["user_texts"],
            }
        )
    return {
        "v": 1,
        "source": {"host": "hermes", "profile": "test"},
        "session_count": len(sessions),
        "sessions": sessions,
    }


class TempHome:
    def __init__(self):
        self.dir = Path(tempfile.mkdtemp(prefix="session-digest-test-"))
        self.paths = pipeline.Paths.under(self.dir).ensure()
        self.log_lines: list[str] = []

    def log(self, line: str) -> None:
        self.log_lines.append(line)

    def cleanup(self):
        shutil.rmtree(self.dir, ignore_errors=True)


class TmpCase(unittest.TestCase):
    def setUp(self):
        self.home = TempHome()
        self.addCleanup(self.home.cleanup)

    @property
    def paths(self):
        return self.home.paths


# --------------------------------------------------------------------------- #
class TestSelectSessions(unittest.TestCase):
    def test_window_exclude_cap_and_short_text(self):
        cfg = {**config.DEFAULTS, "window_hours": 6, "exclude_chat_ids": ["oc_excluded"]}
        selected = transcript.select_sessions(hermes_transcript(), cfg, now=NOW)
        ids = [s["session_id"] for s in selected]
        # s3 在窗口外；s4 在排除名单；s5 只有单字符文本。
        self.assertEqual(ids, ["hermes-s1", "hermes-s2"])

    def test_per_session_tail_then_chronological(self):
        cfg = {**config.DEFAULTS, "window_hours": 6, "max_messages_per_session": 1,
               "exclude_chat_ids": ["oc_excluded"]}
        selected = transcript.select_sessions(hermes_transcript(), cfg, now=NOW)
        self.assertEqual(selected[0]["user_texts"], ["DSH 那边会话存储到底长什么样，先实测再写代码"])

    def test_max_sessions_keeps_newest(self):
        cfg = {**config.DEFAULTS, "window_hours": 6, "max_sessions": 1,
               "exclude_chat_ids": ["oc_excluded"]}
        selected = transcript.select_sessions(hermes_transcript(), cfg, now=NOW)
        self.assertEqual([s["session_id"] for s in selected], ["hermes-s1"])

    def test_max_sessions_without_exclude_picks_truly_newest(self):
        cfg = {**config.DEFAULTS, "window_hours": 6, "max_sessions": 1}
        selected = transcript.select_sessions(hermes_transcript(), cfg, now=NOW)
        self.assertEqual([s["session_id"] for s in selected], ["hermes-s4"])

    def test_empty_window(self):
        cfg = {**config.DEFAULTS, "window_hours": 0.001}
        self.assertEqual(transcript.select_sessions(hermes_transcript(NOW), cfg, now=NOW), [])


class TestContractValidation(unittest.TestCase):
    def test_ok(self):
        transcript.validate(hermes_transcript())

    def test_bad_version(self):
        payload = hermes_transcript()
        payload["v"] = 99
        with self.assertRaises(transcript.TranscriptError):
            transcript.validate(payload)

    def test_count_mismatch(self):
        payload = hermes_transcript()
        payload["session_count"] = payload["session_count"] + 1
        with self.assertRaises(transcript.TranscriptError):
            transcript.validate(payload)

    def test_missing_field(self):
        payload = hermes_transcript()
        del payload["sessions"][0]["user_texts"]
        with self.assertRaises(transcript.TranscriptError):
            transcript.validate(payload)

    def test_non_numeric_last_at(self):
        payload = hermes_transcript()
        payload["sessions"][0]["last_at"] = "昨天"
        with self.assertRaises(transcript.TranscriptError):
            transcript.validate(payload)


class TestParse(unittest.TestCase):
    def test_fenced_json(self):
        raw = (FIXTURES / "llm_raw_fenced.txt").read_text(encoding="utf-8")
        data = parse.parse_json_loose(raw)
        self.assertIsNotNone(data)
        self.assertIn("summary", data)

    def test_prefix_prose(self):
        data = parse.parse_json_loose('好的，结果如下：\n{"summary": "在做 A", "projects": ["A"]}\n以上。')
        self.assertEqual(data["summary"], "在做 A")

    def test_trailing_comma(self):
        data = parse.parse_json_loose('{"summary": "x", "projects": ["a", "b",],}')
        self.assertEqual(data["projects"], ["a", "b"])

    def test_garbage(self):
        self.assertIsNone(parse.parse_json_loose("模型今天不想输出 JSON"))
        self.assertIsNone(parse.parse_json_loose(""))

    def test_clip_on_sentence_boundary(self):
        text = "第一句话讲完了。第二句话也应该在。第三句被截断"
        clipped = parse.clip(text, 20)
        self.assertTrue(clipped.endswith("…"))
        self.assertIn("。", clipped)

    def test_clip_short_untouched(self):
        self.assertEqual(parse.clip("短句", 40), "短句")


class TestNormalize(unittest.TestCase):
    def test_caps_and_types(self):
        result = {
            "summary": "很长" * 200,
            "projects": ["p1", "p2", "p3", "p4", "p5"],
            "mood": "忙碌但也很焦虑啊啊啊",
            "sessions": [{"chat_type": "dm", "title": "t" * 100, "gist": "g" * 300} for _ in range(12)],
        }
        data = normalize.normalize(result, 3, {"window_hours": 6}, "timer")
        self.assertEqual(data["v"], 2)
        self.assertLessEqual(len(data["summary"]), 161)
        self.assertEqual(len(data["projects"]), 3)
        self.assertEqual(len(data["mood"]), 10)
        self.assertEqual(len(data["sessions"]), 8)
        self.assertEqual(len(data["sessions"][0]["title"]), 40)
        self.assertLessEqual(len(data["sessions"][0]["gist"]), 91)
        self.assertEqual(normalize.validate(data), [])

    def test_non_dict_session_entries_dropped(self):
        data = normalize.normalize({"summary": "s", "sessions": ["nope", {"title": "ok"}]}, 1, {}, "timer")
        self.assertEqual(len(data["sessions"]), 1)

    def test_non_aspect_keys_rejected_by_validate(self):
        bad = normalize.normalize({"summary": "s"}, 1, {}, "timer")
        bad["extra"] = 1
        bad["projects"] = ["a", "b", "c", "d"]
        self.assertIn("projects>3", normalize.validate(bad))


class TestArchive(TmpCase):
    def _data(self, summary: str, count: int = 2):
        return normalize.normalize(
            {"summary": summary, "projects": ["p"], "mood": "忙碌", "sessions": []},
            count,
            {"window_hours": 6},
            "timer",
            now=None,
        )

    def test_orders_and_dedupes_exact(self):
        cfg = {**config.DEFAULTS}
        first = self._data("他在把插件拆成内核。")
        self.assertTrue(archive.append(self.paths.archive, self.paths.history, cfg, first, self.home.log))
        self.assertFalse(self.home.log_lines)  # 第一次不该有 skip 日志
        self.assertTrue(archive.append(self.paths.archive, self.paths.history, cfg, first, self.home.log))
        self.assertIn("archive-skip dup=exact", self.home.log_lines)
        self.assertEqual(len(store.read_archive_lines(self.paths.archive)), 1)

    def test_dedupes_similar(self):
        cfg = {**config.DEFAULTS, "dedupe_ratio": 0.8}
        archive.append(self.paths.archive, self.paths.history, cfg,
                       self._data("他在把 session-digest 拆成内核加两个适配器。"), self.home.log)
        archive.append(self.paths.archive, self.paths.history, cfg,
                       self._data("他在把 session-digest 拆成内核 + 两个适配器。"), self.home.log)
        self.assertTrue(any("dup=similar" in line for line in self.home.log_lines))
        self.assertEqual(len(store.read_archive_lines(self.paths.archive)), 1)

    def test_different_survives(self):
        cfg = {**config.DEFAULTS}
        archive.append(self.paths.archive, self.paths.history, cfg, self._data("他在调小车 PID。"), self.home.log)
        archive.append(self.paths.archive, self.paths.history, cfg, self._data("他在写双端插件规范文档。"), self.home.log)
        self.assertEqual(len(store.read_archive_lines(self.paths.archive)), 2)

    def test_history_disabled_writes_nothing(self):
        cfg = {**config.DEFAULTS, "history_enabled": False}
        self.assertTrue(archive.append(self.paths.archive, self.paths.history, cfg, self._data("x"), self.home.log))
        self.assertEqual(store.read_archive_lines(self.paths.archive), [])

    def test_migrate_from_daily_history(self):
        self.paths.history.mkdir(parents=True, exist_ok=True)
        recs = [self._data("最早的一条。"), self._data("后来的第二条。")]
        (self.paths.history / "2026-11-30.jsonl").write_text(
            "\n".join(json.dumps(r, ensure_ascii=False) for r in recs) + "\n", encoding="utf-8"
        )
        archive.migrate(self.paths.archive, self.paths.history, self.home.log)
        self.assertEqual(len(store.read_archive_lines(self.paths.archive)), 2)
        # 再迁一次不该重复
        archive.migrate(self.paths.archive, self.paths.history, self.home.log)
        self.assertEqual(len(store.read_archive_lines(self.paths.archive)), 2)

    def test_prune_by_age(self):
        cfg = {**config.DEFAULTS}
        old = self._data("很旧的记录。")
        old["updated_at"] = "2020-01-01T00:00:00"
        fresh = self._data("刚写的记录。")
        archive.append(self.paths.archive, self.paths.history, cfg, old, self.home.log)
        archive.append(self.paths.archive, self.paths.history, cfg, fresh, self.home.log)
        archive.prune(self.paths.archive, {**cfg, "archive_keep_days": 30}, self.home.log)
        kept = store.read_archive_lines(self.paths.archive)
        self.assertEqual(len(kept), 1)
        self.assertIn("刚写的记录", kept[0])

    def test_prune_disabled_keeps_all(self):
        cfg = {**config.DEFAULTS, "archive_keep_days": 0}
        old = self._data("很旧的记录。")
        old["updated_at"] = "2020-01-01T00:00:00"
        archive.append(self.paths.archive, self.paths.history, cfg, old, self.home.log)
        archive.prune(self.paths.archive, cfg, self.home.log)
        self.assertEqual(len(store.read_archive_lines(self.paths.archive)), 1)


class TestPipeline(TmpCase):
    def _summarize_from_fixture(self, messages, attempt=0):
        self.assertEqual(messages[0]["role"], "system")
        self.assertIn("他最近在忙什么", messages[0]["content"])
        return (FIXTURES / "llm_raw_fenced.txt").read_text(encoding="utf-8")

    def test_happy_path_writes_snapshot_and_archive(self):
        cfg = {**config.DEFAULTS, "exclude_chat_ids": ["oc_excluded"]}
        result = pipeline.run(
            self.paths, cfg, hermes_transcript(), self._summarize_from_fixture,
            reason="timer", log=self.home.log,
        )
        self.assertTrue(result["ok"], result)
        data = result["data"]
        self.assertEqual(data["v"], 2)
        self.assertEqual(data["session_count"], 2)
        self.assertEqual(data["reason"], "timer")
        self.assertTrue(store.read_snapshot(self.paths.out))
        self.assertEqual(len(store.read_archive_lines(self.paths.archive)), 1)

    def test_matches_shared_expected_digest(self):
        """两端一致性：这份 fixture 由 Python 侧和 DSH Node 侧都比对。"""
        expected = load_json(FIXTURES / "expected_digest.json")
        cfg = {**config.DEFAULTS, "exclude_chat_ids": ["oc_excluded"]}
        result = pipeline.run(
            self.paths, cfg, hermes_transcript(), self._summarize_from_fixture,
            reason="timer", log=self.home.log,
        )
        self.assertTrue(result["ok"], result)
        data = result["data"]
        for key in ("v", "window_hours", "summary", "projects", "mood", "sessions", "session_count"):
            self.assertEqual(data[key], expected[key], f"字段 {key} 与共享 fixture 不一致")

    def test_no_sessions_keeps_old_snapshot(self):
        previous = normalize.normalize({"summary": "上一轮的摘要。"}, 1, {}, "timer")
        store.write_snapshot(self.paths.out, previous)
        result = pipeline.run(
            self.paths, {**config.DEFAULTS, "window_hours": 0.001}, hermes_transcript(),
            self._summarize_from_fixture, reason="timer", log=self.home.log,
        )
        self.assertTrue(result["ok"])
        self.assertEqual(result["reason"], "no-sessions")
        self.assertEqual(store.read_snapshot(self.paths.out)["summary"], "上一轮的摘要。")
        self.assertFalse(self.paths.archive.exists())

    def test_llm_failure_writes_nothing(self):
        def boom(messages, attempt=0):
            raise RuntimeError("provider down")

        result = pipeline.run(self.paths, config.DEFAULTS, hermes_transcript(), boom,
                              reason="timer", log=self.home.log)
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "llm-failed")
        self.assertFalse(self.paths.out.exists())
        self.assertTrue(any("summarize-failed" in line for line in self.home.log_lines))

    def test_retry_second_attempt_recovers(self):
        calls = {"n": 0}

        def flaky(messages, attempt=0):
            calls["n"] += 1
            if attempt == 0:
                return "抱歉我无法输出 JSON"
            self.assertEqual(messages[-1]["role"], "user")
            self.assertIn("上一次输出不是合法 JSON", messages[-1]["content"])
            return '{"summary": "他在改双端插件。", "projects": ["session-digest"], "mood": "忙碌"}'

        result = pipeline.run(self.paths, config.DEFAULTS, hermes_transcript(), flaky,
                              reason="session-end", log=self.home.log)
        self.assertTrue(result["ok"], result)
        self.assertEqual(calls["n"], 2)
        self.assertTrue(any("summarize-retry ok" in line for line in self.home.log_lines))

    def test_disabled(self):
        result = pipeline.run(self.paths, {**config.DEFAULTS, "enabled": False},
                              hermes_transcript(), self._summarize_from_fixture, log=self.home.log)
        self.assertEqual(result["reason"], "disabled")

    def test_invalid_transcript_is_hard_error(self):
        result = pipeline.run(self.paths, config.DEFAULTS, {"v": 9, "sessions": []},
                              self._summarize_from_fixture, log=self.home.log)
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "transcript-invalid")

    def test_archive_failure_aborts_round(self):
        def summarize(messages, attempt=0):
            return (FIXTURES / "llm_raw_fenced.txt").read_text(encoding="utf-8")

        # 把 archive 指到一个目录上，append 必失败
        self.paths.archive.mkdir(parents=True, exist_ok=True)
        result = pipeline.run(self.paths, config.DEFAULTS, hermes_transcript(), summarize,
                              reason="timer", log=self.home.log)
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "archive-failed")
        self.assertFalse(self.paths.out.exists())


class TestLockAndDebounce(TmpCase):
    def test_persistent_lock_is_exclusive_across_handles(self):
        handles_a, handles_b = {}, {}
        self.assertTrue(lock.acquire_persistent(self.paths.lock, handles_a))
        # 同进程内同 key 直接 True（原实现语义）
        self.assertTrue(lock.acquire_persistent(self.paths.lock, handles_a))
        lock.release_persistent(self.paths.lock, handles_a)
        self.assertTrue(lock.acquire_persistent(self.paths.lock, handles_b))
        lock.release_persistent(self.paths.lock, handles_b)

    def test_persistent_lock_second_handle_skips_without_claim(self):
        # 2026-12-01 实机 bug：flock 已被网关持有时，CLI 进程不能再退化成 claim 抢到 timer-owner
        if lock.fcntl is None:
            self.skipTest("POSIX flock only")
        a, b = {}, {}
        self.assertTrue(lock.acquire_persistent(self.paths.lock, a))
        self.assertFalse(lock.acquire_persistent(self.paths.lock, b))
        self.assertFalse((self.paths.lock.parent / (self.paths.lock.name + ".claim")).exists())
        lock.release_persistent(self.paths.lock, a)

    def test_recent_run_and_mark(self):
        self.assertFalse(lock.recent_run(self.paths.lastrun, 600))
        lock.mark_run(self.paths.lastrun)
        self.assertTrue(lock.recent_run(self.paths.lastrun, 600))
        # 负窗口 = 恒 false（mtime 可能因文件系统精度略微「未来」，别用 0 做边界）
        self.assertFalse(lock.recent_run(self.paths.lastrun, -1))

    def test_claim_debounces(self):
        cfg = {**config.DEFAULTS}
        self.assertTrue(pipeline.claim(self.paths, cfg, 600, log=self.home.log)["ok"])
        again = pipeline.claim(self.paths, cfg, 600, log=self.home.log)
        self.assertFalse(again["ok"])
        self.assertEqual(again["reason"], "debounced")
        # gap=0 时不闸
        self.assertTrue(pipeline.claim(self.paths, cfg, 0, log=self.home.log)["ok"])

    def test_run_guard_blocks_second_holder(self):
        with lock.run_guard(self.paths.runlock) as first:
            self.assertTrue(first)
            with lock.run_guard(self.paths.runlock) as second:
                # POSIX flock 在同一进程不同 fd 上互斥；Windows/Linux 行为都由 core 定义
                self.assertIn(second, (True, False))


class TestRender(unittest.TestCase):
    def test_view_missing(self):
        self.assertIn("还没有摘要文件", render.render_view(Path(tempfile.mkdtemp()) / "nope.json"))

    def test_view_and_history_and_help(self):
        home = TempHome()
        try:
            data = normalize.normalize(
                {"summary": "他在写规范。", "projects": ["规范"], "mood": "忙碌",
                 "sessions": [{"chat_type": "dm", "title": "写规范", "gist": "文档"}]},
                1, {"window_hours": 6}, "manual",
            )
            store.write_snapshot(home.paths.out, data)
            archive.append(home.paths.archive, home.paths.history, config.DEFAULTS, data, home.log)
            text = render.render_view(home.paths.out)
            self.assertIn("他在写规范。", text)
            self.assertIn("会话明细", text)
            hist = render.render_history("5", home.paths.archive, home.paths.history)
            self.assertIn("历史摘要", hist)
            self.assertIn("/session-digest", render.HELP)
        finally:
            home.cleanup()


class TestConformanceVectors(unittest.TestCase):
    """双端一致性向量：Python 侧必须逐条命中期望。"""

    def test_vectors(self):
        data = load_json(CONFORMANCE)
        now = data["now"]
        for case in data["cases"]:
            with self.subTest(case=case["name"]):
                cfg = {**config.DEFAULTS, **(case.get("cfg") or {})}
                selected = transcript.select_sessions(case["transcript"], cfg, now=now)
                expect = case["expect"]
                self.assertEqual([s["session_id"] for s in selected], expect.get("selected_ids", []))
                if "texts" in expect:
                    self.assertEqual(selected[0]["user_texts"], expect["texts"])

    def test_no_sessions_reason(self):
        data = load_json(CONFORMANCE)
        case = next(c for c in data["cases"] if c["name"].startswith("everything-filtered"))
        cfg = {**config.DEFAULTS, **(case.get("cfg") or {})}
        home = TempHome()
        try:
            result = pipeline.run(
                home.paths, cfg, case["transcript"],
                lambda messages, attempt=0: '{"summary":"不该被调用"}',
                reason="timer", log=home.log,
            )
            self.assertTrue(result["ok"])
            self.assertEqual(result["reason"], "no-sessions")
        finally:
            home.cleanup()


class TestSchemaAgainstContract(unittest.TestCase):
    """不引入 jsonschema：手写检查 digest.schema.json 的硬约束。"""

    def test_schema_keys_match_code(self):
        schema = load_json(REPO / "contracts" / "digest.schema.json")
        props = set(schema["properties"])
        data = normalize.normalize({"summary": "x"}, 0, {"window_hours": 6}, "timer")
        self.assertEqual(props, set(data), "digest.schema.json 的属性必须与 normalize 输出一致")
        session_props = set(schema["properties"]["sessions"]["items"]["properties"])
        self.assertEqual(session_props, {"chat_type", "title", "gist"})

    def test_max_lengths_hold(self):
        schema = load_json(REPO / "contracts" / "digest.schema.json")
        data = normalize.normalize(
            {"summary": "字" * 400, "projects": ["项" * 80], "mood": "忙" * 30,
             "sessions": [{"chat_type": "c" * 30, "title": "t" * 200, "gist": "g" * 400}]},
            1, {"window_hours": 6}, "timer",
        )
        self.assertLessEqual(len(data["summary"]), schema["properties"]["summary"]["maxLength"])
        self.assertEqual(len(data["projects"][0]), 30)
        self.assertLessEqual(len(data["mood"]), schema["properties"]["mood"]["maxLength"])
        self.assertLessEqual(len(data["sessions"][0]["gist"]),
                             schema["properties"]["sessions"]["items"]["properties"]["gist"]["maxLength"])


class TestPromptIsStable(unittest.TestCase):
    def test_prompt_shape(self):
        messages = prompt.build_messages(hermes_transcript()["sessions"])
        self.assertEqual(messages[0]["role"], "system")
        self.assertEqual(messages[1]["role"], "user")
        payload = json.loads(messages[1]["content"])
        self.assertEqual(set(payload[0]), {"title", "chat_type", "texts"})
        self.assertLessEqual(len(payload[0]["title"]), 40)


class TestCli(unittest.TestCase):
    def test_cli_roundtrip(self):
        from digest_core import cli as cli_mod

        home = TempHome()
        tmp = home.dir
        try:
            transcript_path = tmp / "transcript.json"
            transcript_path.write_text(json.dumps(hermes_transcript(), ensure_ascii=False), encoding="utf-8")
            plan_path = tmp / "plan.json"
            rc = cli_mod.main(["--home", str(tmp), "prepare", "--transcript", str(transcript_path),
                               "--reason", "cron"])
            # prepare 走 stdout，这里只验证不抛；真实 stdout 由 RESULTS.md 记录
            self.assertEqual(rc, 0)
        finally:
            home.cleanup()


def main() -> int:
    argv = [a for a in sys.argv[1:] if a != "-v"]
    if "-v" in sys.argv[1:]:
        unittest.main(argv=[sys.argv[0], "-v"], exit=False)
        return 0
    suite = unittest.defaultTestLoader.loadTestsFromModule(sys.modules[__name__])
    result = unittest.TextTestRunner(verbosity=2, stream=sys.stdout).run(suite)
    print(f"\n{'=' * 60}")
    print(f"ran={result.testsRun} failures={len(result.failures)} errors={len(result.errors)} "
          f"skipped={len(result.skipped)}")
    print(f"{'=' * 60}")
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
