"""Unit tests for the quorum hostbroker companion plugin."""

from __future__ import annotations

import importlib.util
import os
import re
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

HAS_HOSTBROKER = importlib.util.find_spec("hostbroker") is not None
if HAS_HOSTBROKER:
    from hostbroker import approvals, core
    from hostbroker.core import Broker, settings

import quorum_hostbroker as plugin


class _Harness:
    """Minimal Broker harness that captures registered raw tool callables."""

    def __init__(self, quorum_dir: Path, state_dir: Path, *,
                 owner: str = "Alice", agent: str = "nanobot", language: str = "en"):
        self.quorum_dir = quorum_dir
        self.state_dir = state_dir
        self._saved = (
            settings.owner,
            settings.agent,
            settings.language,
            settings.state_dir,
            settings.env_file,
            settings.max_output,
        )
        settings.owner = owner
        settings.agent = agent
        settings.language = language
        settings.state_dir = state_dir
        settings.env_file = None
        settings.max_output = 20_000

        self.broker = Broker("test-quorum")
        self.tools: dict[str, object] = {}
        orig_tool = self.broker.tool

        def capture_tool(name=None, **kw):
            dec = orig_tool(name=name, **kw)

            def inner(fn):
                res = dec(fn)
                self.tools[name or fn.__name__] = fn
                return res

            return inner

        self.broker.tool = capture_tool
        plugin.register(self.broker, {"dir": str(quorum_dir)})

    def close(self) -> None:
        (
            settings.owner,
            settings.agent,
            settings.language,
            settings.state_dir,
            settings.env_file,
            settings.max_output,
        ) = self._saved


class TestRegistrationAndMeta(unittest.TestCase):
    def test_meta_structure(self):
        self.assertEqual(plugin.META["name"], "quorum")
        self.assertIsInstance(plugin.META["summary"], str)
        self.assertIn("dir", plugin.META["options"])
        self.assertIsInstance(plugin.META["manual_steps"], list)
        self.assertTrue(plugin.META["manual_steps"])

    @unittest.skipUnless(HAS_HOSTBROKER, "nanobot-host-broker not installed")
    def test_tools_and_approval_kind(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            h = _Harness(root / "quorum", root / "state", owner="Alice", agent="nanobot")
            try:
                self.assertEqual(
                    set(h.tools),
                    {"quorum_request", "quorum_run", "quorum_status", "quorum_read"},
                )
                self.assertEqual(
                    h.broker.tool_meta["quorum_read"],
                    {"trust": "untrusted", "effect": "read"},
                )
                self.assertIn(("quorum", "quorum_run"), h.broker.kinds)
                # Ensure docstrings fill {owner} and leave no raw placeholder
                mcp_tools = {t.name: t.description for t in h.broker.mcp._tool_manager.list_tools()}
                self.assertIn("Alice", mcp_tools["quorum_request"])
                self.assertNotIn("{owner}", mcp_tools["quorum_request"])
                self.assertIn("Alice", mcp_tools["quorum_run"])
                self.assertNotIn("{owner}", mcp_tools["quorum_run"])
            finally:
                h.close()


@unittest.skipUnless(HAS_HOSTBROKER, "nanobot-host-broker not installed")
class TestQuorumRequest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.quorum_dir = self.root / "quorum"
        self.quorum_dir.mkdir()
        self.state_dir = self.root / "state"

    def tearDown(self):
        self.tmp.cleanup()

    def test_rejects_short_question(self):
        h = _Harness(self.quorum_dir, self.state_dir)
        try:
            with mock.patch("hostbroker.approvals.request") as req_mock:
                out = h.tools["quorum_request"]("too short?")
            self.assertIn("too short", out)
            req_mock.assert_not_called()
        finally:
            h.close()

    def test_approval_payload_english(self):
        h = _Harness(self.quorum_dir, self.state_dir, owner="Alice", agent="mybot", language="en")
        try:
            question = "Should we adopt SQLite WAL mode or Postgres for a single-host service with {agent} writes?"
            with mock.patch("hostbroker.approvals.request", return_value="abcd1234") as req_mock:
                out = h.tools["quorum_request"](question)
            self.assertIn("request_id=abcd1234", out)
            self.assertIn("Alice", out)
            req_mock.assert_called_once()
            kind, payload, summary, what = req_mock.call_args.args
            self.assertEqual(kind, "quorum")
            self.assertEqual(payload, {"question": question})
            self.assertEqual(summary, question[:200])
            self.assertIn("mybot requests a quorum run", what)
            self.assertIn("Question: ", what)
            # {agent} inside user's question must not be expanded
            self.assertIn("{agent} writes?", what)
        finally:
            h.close()

    def test_approval_payload_french_and_truncation(self):
        h = _Harness(self.quorum_dir, self.state_dir, owner="Alice", agent="nanobot", language="fr")
        try:
            long_q = "Q" * 600
            with mock.patch("hostbroker.approvals.request", return_value="deadbeef") as req_mock:
                out = h.tools["quorum_request"](long_q)
            self.assertIn("request_id=deadbeef", out)
            kind, payload, summary, what = req_mock.call_args.args
            self.assertEqual(kind, "quorum")
            self.assertEqual(payload["question"], long_q)
            self.assertEqual(len(summary), 200)
            self.assertIn("nanobot demande un quorum", what)
            self.assertIn("Question : ", what)
            self.assertTrue(what.endswith("Q" * 500 + "…"))
        finally:
            h.close()

    def test_approval_error_propagates_message(self):
        h = _Harness(self.quorum_dir, self.state_dir)
        try:
            question = "A sufficiently long architectural question with enough context to pass."
            with mock.patch("hostbroker.approvals.request", side_effect=approvals.ApprovalError("telegram down")):
                out = h.tools["quorum_request"](question)
            self.assertEqual(out, "telegram down")
        finally:
            h.close()


@unittest.skipUnless(HAS_HOSTBROKER, "nanobot-host-broker not installed")
class TestQuorumRun(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.quorum_dir = self.root / "quorum"
        self.quorum_dir.mkdir()
        self.state_dir = self.root / "state"

    def tearDown(self):
        self.tmp.cleanup()

    def test_models_validation(self):
        h = _Harness(self.quorum_dir, self.state_dir)
        try:
            for bad in ["gemini;rm -rf /", "Gemini", "gemini, codex", ",gemini", "gemini,", "a/b"]:
                with mock.patch("hostbroker.approvals.check") as chk:
                    out = h.tools["quorum_run"]("rid1", "123456", models=bad)
                self.assertEqual(out, "models must be comma-separated labels", f"bad={bad!r}")
                chk.assert_not_called()
        finally:
            h.close()

    def test_refuses_when_already_running(self):
        h = _Harness(self.quorum_dir, self.state_dir)
        try:
            core.write_json(self.state_dir / "quorum-runs.json", {
                "nanobot-20261218-120000-abcdef": {"pid": 99999, "started": time.time()}
            })
            with mock.patch.object(plugin, "_pid_alive", return_value=True), \
                 mock.patch("hostbroker.approvals.check") as chk:
                out = h.tools["quorum_run"]("rid1", "123456")
            self.assertIn("already running", out)
            chk.assert_not_called()
        finally:
            h.close()

    def test_starts_subprocess_and_sanitizes_agent_prefix(self):
        cases = [
            ("nanobot", "nanobot"),
            ("My Bot!", "my-bot"),
            ("!!!", "agent"),
        ]
        for agent_name, expected_prefix in cases:
            with self.subTest(agent=agent_name):
                state_dir = self.root / f"state-{expected_prefix}-{agent_name.count('!')}"
                h = _Harness(self.quorum_dir, state_dir, agent=agent_name)
                try:
                    fake_proc = mock.Mock(pid=4242)
                    with mock.patch("hostbroker.approvals.check", return_value={"question": "Full test question"}) as chk, \
                         mock.patch("subprocess.Popen", return_value=fake_proc) as popen_mock:
                        out = h.tools["quorum_run"]("abcd1234", "654321", models="gemini,codex-1.5")

                    chk.assert_called_once_with("quorum", "abcd1234", "654321")
                    m = re.match(r"^run_id=([^\s]+) started\.", out)
                    self.assertIsNotNone(m, out)
                    run_id = m.group(1)
                    self.assertRegex(run_id, rf"^{re.escape(expected_prefix)}-\d{{8}}-\d{{6}}-[0-9a-f]{{6}}$")
                    self.assertIsNotNone(plugin.RUN_ID_RE.fullmatch(run_id))

                    argv = popen_mock.call_args.args[0]
                    self.assertEqual(argv[:4], [sys.executable, "-m", "quorum", "run"])
                    self.assertEqual(argv[4:6], ["--models", "gemini,codex-1.5"])
                    self.assertEqual(argv[7], str(self.quorum_dir / "history" / run_id))
                    env = popen_mock.call_args.kwargs["env"]
                    self.assertEqual(env["QUORUM_HOME"], str(self.quorum_dir))
                    self.assertNotIn("PYTHONPATH", env)

                    qfile = Path(argv[6])
                    self.assertEqual(qfile.read_text(), "Full test question\n")
                    self.assertEqual(popen_mock.call_args.kwargs["cwd"], str(state_dir / "runs" / run_id / "cwd"))
                    self.assertTrue(popen_mock.call_args.kwargs["start_new_session"])

                    runs = core.read_json(state_dir / "quorum-runs.json", {})
                    self.assertEqual(runs[run_id]["pid"], 4242)
                finally:
                    h.close()


@unittest.skipUnless(HAS_HOSTBROKER, "nanobot-host-broker not installed")
class TestQuorumStatusAndRead(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.quorum_dir = self.root / "quorum"
        self.quorum_dir.mkdir()
        self.state_dir = self.root / "state"
        self.h = _Harness(self.quorum_dir, self.state_dir)

    def tearDown(self):
        self.h.close()
        self.tmp.cleanup()

    def test_status_unknown_and_with_outputs(self):
        self.assertEqual(self.h.tools["quorum_status"]("nonexistent"), "unknown run_id")

        run_id = "nanobot-20261218-120000-a1b2c3"
        core.write_json(self.state_dir / "quorum-runs.json", {
            run_id: {"pid": 12345, "started": time.time() - 125}
        })
        run_dir = self.quorum_dir / "history" / run_id
        (run_dir / "statuses").mkdir(parents=True)
        (run_dir / "raw").mkdir(parents=True)
        (run_dir / "statuses" / "codex.status").write_text("done\n")
        (run_dir / "raw" / "codex.txt").write_text("hello world")

        with mock.patch.object(plugin, "_pid_alive", return_value=False):
            out = self.h.tools["quorum_status"](run_id)
        self.assertIn(f"{run_id}: finished (2 min)", out)
        self.assertIn("- codex: done (11 bytes)", out)

    def test_status_missing_run_dir_shows_runner_log(self):
        run_id = "nanobot-20261218-120000-dead00"
        core.write_json(self.state_dir / "quorum-runs.json", {
            run_id: {"pid": 12345, "started": time.time()}
        })
        log = self.state_dir / "runs" / run_id / "runner.log"
        log.parent.mkdir(parents=True)
        log.write_text("boom: missing API key\n")

        with mock.patch.object(plugin, "_pid_alive", return_value=False):
            out = self.h.tools["quorum_status"](run_id)
        self.assertIn("no run directory was created", out)
        self.assertIn("boom: missing API key", out)

    def test_read_validation_and_pagination(self):
        run_id = "my-bot-20261218-120000-00ff11"
        run_dir = self.quorum_dir / "history" / run_id
        (run_dir / "raw").mkdir(parents=True)
        (run_dir / "question.txt").write_text("The question body")
        (run_dir / "raw" / "codex.txt").write_text("A" * 1500 + "B" * 500)

        self.assertEqual(self.h.tools["quorum_read"]("../escape", "question"), "unknown run_id")
        self.assertEqual(self.h.tools["quorum_read"]("nanobot-20261218-120000-ffffff", "question"), "unknown run_id")
        self.assertEqual(self.h.tools["quorum_read"](run_id, "../etc/passwd"), "invalid name")
        self.assertEqual(self.h.tools["quorum_read"](run_id, "missing"), "no such output: missing")

        q_out = self.h.tools["quorum_read"](run_id, "question")
        self.assertEqual(q_out, "The question body\n[end]")

        part1 = self.h.tools["quorum_read"](run_id, "codex", offset=0, max_chars=1000)
        self.assertTrue(part1.startswith("A" * 1000))
        self.assertIn("[next offset: 1000 of 2000]", part1)

        part2 = self.h.tools["quorum_read"](run_id, "codex", offset=1000, max_chars=1000)
        self.assertTrue(part2.startswith("A" * 500 + "B" * 500))
        self.assertTrue(part2.endswith("\n[end]"))


class TestCheckPrereqs(unittest.TestCase):
    @unittest.skipUnless((Path(plugin.__file__).resolve().parent / "models.yaml").is_file(),
                         "plugin is an installed copy, not a repo checkout")
    def test_default_dir_finds_repo_models_yaml(self):
        checks = plugin.check_prereqs({})
        self.assertEqual(len(checks), 1)
        self.assertEqual(checks[0]["name"], "models.yaml")
        self.assertTrue(checks[0]["ok"], checks[0]["detail"])

    def test_missing_unreadable_and_present(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            res = plugin.check_prereqs({"dir": str(d)})
            self.assertFalse(res[0]["ok"])
            self.assertIn("not found", res[0]["detail"])

            (d / "models.yaml").mkdir()
            res = plugin.check_prereqs({"dir": str(d)})
            self.assertFalse(res[0]["ok"])
            self.assertIn("not a readable file", res[0]["detail"])

            (d / "models.yaml").rmdir()
            (d / "models.yaml").write_text("models: {}\n")
            res = plugin.check_prereqs({"dir": str(d)})
            self.assertTrue(res[0]["ok"])
            self.assertIn("found at", res[0]["detail"])

    def test_no_quorum_sh_needed(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "models.yaml").write_text("models: {}\n")
            self.assertTrue(plugin.check_prereqs({"dir": tmp})[0]["ok"])


if __name__ == "__main__":
    unittest.main()
