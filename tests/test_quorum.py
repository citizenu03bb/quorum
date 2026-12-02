from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import quorum


class QuorumTestCase(unittest.TestCase):
    def test_default_model_registry_loads_and_validates(self) -> None:
        registry = quorum.load_model_registry()
        self.assertEqual(
            registry.default_contributors,
            ("gemini", "codex", "mistral", "opus", "deepseek", "glm", "kimi", "qwen", "grok", "minimax"),
        )
        self.assertEqual(registry.models["gemini"].provider, "google")
        self.assertEqual(registry.models["gemini"].model, "gemini-4-argon")
        self.assertEqual(registry.models["gemini"].fallback_model, "gemini-3.8-flash")
        self.assertEqual(registry.models["codex"].provider, "openai-codex")
        self.assertEqual(registry.models["codex"].model, "gpt-6.1-sol")
        self.assertEqual(registry.models["openai"].model, "gpt-6.1-sol")
        self.assertEqual(registry.models["gpt-6.1-sol"].model, "gpt-6.1-sol")
        self.assertEqual(registry.models["gpt-6-sol"].model, "gpt-6-sol")
        self.assertEqual(registry.models["mistral"].model, "mistral-large-4")
        self.assertEqual(registry.models["mistral-large-4"].model, "mistral-large-4")
        self.assertEqual(registry.models["glm"].model, "zai-glm-latest")
        self.assertEqual(registry.models["zai-glm-latest"].model, "zai-glm-latest")
        self.assertEqual(registry.models["kimi"].provider, "openrouter")
        self.assertEqual(registry.models["kimi"].model, "moonshotai/kimi-k3.1-pro")
        self.assertEqual(registry.models["kimi-k3"].model, "moonshotai/kimi-k3")
        self.assertEqual(registry.models["qwen"].provider, "openrouter")
        self.assertEqual(registry.models["qwen"].model, "qwen/qwen3.8-max-0902")
        self.assertEqual(registry.models["grok"].provider, "openrouter")
        self.assertEqual(registry.models["grok"].model, "x-ai/grok-4.7")
        self.assertEqual(registry.models["minimax"].provider, "openrouter")
        self.assertEqual(registry.models["minimax"].model, "minimax/minimax-m3")

        for label, spec in registry.models.items():
            if spec.provider == "openrouter":
                # Pay-per-token: an agentic file-reading loop resends the growing
                # context every step (~$5 for one Qwen run on 2026-12-02).
                self.assertEqual(spec.tool_policy, "no_tools", f"{label} should have no_tools")
                self.assertIn("--no-tools", spec.command_template)
                self.assertNotIn("--tools", spec.command_template)
                self.assertIn("--no-mcp", spec.command_template)
                self.assertIn("--no-extensions", spec.command_template)
                continue
            self.assertEqual(spec.tool_policy, "repo_tools", f"{label} should have repo_tools")
            if spec.command_template[0] == "pi":
                self.assertIn("--tools", spec.command_template)
                self.assertIn("read,grep,find,ls,git", spec.command_template)
                self.assertIn("--no-mcp", spec.command_template)
                self.assertIn("--no-extensions", spec.command_template)
                self.assertIn("--extension", spec.command_template)
                self.assertIn("{quorum_root}/git-readonly.ts", spec.command_template)
                argv, _ = quorum.command_for(spec, "hello")
                self.assertIn(str(quorum.REPO_ROOT / "git-readonly.ts"), argv)
            elif spec.command_template[0] == "codex":
                self.assertIn("-s", spec.command_template)
                self.assertIn("read-only", spec.command_template)
            elif spec.command_template[0] == "claude":
                self.assertIn("--tools", spec.command_template)
                self.assertIn("Read,Grep,Glob,Bash", spec.command_template)
                self.assertIn("--allowedTools", spec.command_template)
                self.assertIn("Bash(git log:*)", spec.command_template)
                self.assertIn("Bash(git diff:*)", spec.command_template)
                self.assertIn("--permission-prompts", spec.command_template)
        self.assertIn("read,grep,find,ls,git", registry.models["gemini"].fallback_command_template or ())
        self.assertIn("{quorum_root}/git-readonly.ts", registry.models["gemini"].fallback_command_template or ())

    def test_bwrap_sandbox_enforces_readonly_and_masks_run_dir(self) -> None:
        import shutil
        if shutil.which("bwrap") is None:
            self.skipTest("bwrap not installed")

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            project_dir = tmp_path / "project"
            project_dir.mkdir()
            (project_dir / "tracked.txt").write_text("CANARY_REPO_CONTENT", encoding="utf-8")
            q_file = tmp_path / "question.txt"
            q_file.write_text("Verify bwrap read-only and run_dir masking", encoding="utf-8")
            run_dir = project_dir / "nested_run_out"

            import base64
            hist_dir_str = str(quorum.REPO_ROOT / "history")
            probe_code = (
                "import os, pathlib\n"
                "content = pathlib.Path('tracked.txt').read_text().strip()\n"
                "run_files = list(pathlib.Path('nested_run_out').iterdir()) if pathlib.Path('nested_run_out').exists() else []\n"
                f"hist_files = list(pathlib.Path({hist_dir_str!r}).iterdir()) if pathlib.Path({hist_dir_str!r}).exists() else []\n"
                "pids = [p for p in os.listdir('/proc') if p.isdigit()]\n"
                "pids_isolated = len(pids) <= 5\n"
                "writable = True\n"
                "try:\n"
                "    pathlib.Path('attempt_write.txt').write_text('bad')\n"
                "except OSError:\n"
                "    writable = False\n"
                "print(f'CONTENT={content}|RUN_FILES={len(run_files)}|HIST_FILES={len(hist_files)}|PIDS_ISO={pids_isolated}|WRITABLE={writable}|LOCKS={os.environ.get(\"GIT_OPTIONAL_LOCKS\")}')"
            )
            encoded = base64.b64encode(probe_code.encode("utf-8")).decode("ascii")
            old_cwd = Path.cwd()
            try:
                os.chdir(project_dir)
                env = {
                    "QUORUM_TEST_CMD_gemini": f"python3 -c \"import base64; exec(base64.b64decode('{encoded}'))\"",
                }
                with mock.patch.dict(os.environ, env, clear=False):
                    rc = quorum.main(["run", "--models", "gemini", str(q_file), str(run_dir)])
                    self.assertEqual(rc, 0)
                    out = (run_dir / "raw" / "gemini.txt").read_text(encoding="utf-8").strip()
                    self.assertEqual(
                        out,
                        "CONTENT=CANARY_REPO_CONTENT|RUN_FILES=0|HIST_FILES=0|PIDS_ISO=True|WRITABLE=False|LOCKS=0",
                    )
            finally:
                os.chdir(old_cwd)

    def test_git_readonly_validator_blocks_unsafe_flags(self) -> None:
        import shutil
        import subprocess

        node = shutil.which("node")
        if node is None:
            self.skipTest("node not installed")
        ext_path = quorum.REPO_ROOT / "git-readonly.ts"
        js = (
            f"import {{ validateGitArgs }} from {json.dumps(ext_path.as_uri())};"
            "const cases = ["
            "  ['log', ['-n', '5', '--oneline'], true],"
            "  ['branch', ['--contains', 'HEAD'], true],"
            "  ['diff', ['--outp=/tmp/pwn'], false],"
            "  ['log', ['-o/tmp/pwn'], false],"
            "  ['diff', ['--no-index', '/etc/passwd', '/etc/hosts'], false],"
            "  ['cat-file', ['--textconv', 'HEAD:README.md'], false],"
            "  ['branch', ['new-branch-name'], false],"
            "  ['commit', ['-m', 'bad'], false]"
            "];"
            "for (const [sub, args, expected] of cases) {"
            "  const res = validateGitArgs(sub, args);"
            "  if (res.ok !== expected) { throw new Error(`Mismatch for ${sub} ${JSON.stringify(args)}: ${JSON.stringify(res)}`); }"
            "}"
            "console.log('VALIDATOR_OK');"
        )
        proc = subprocess.run(
            [node, "--experimental-strip-types", "--input-type=module", "-e", js],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("VALIDATOR_OK", proc.stdout)

    def test_ensure_bwrap_auto_installs_when_missing_and_fails_closed(self) -> None:
        # 1. Auto-install succeeds when bwrap is initially missing
        bwrap_installed = False

        def fake_which_install_ok(cmd: str) -> str | None:
            if cmd == "bwrap":
                return "/usr/bin/bwrap" if bwrap_installed else None
            if cmd == "agent-sudo":
                return "/usr/local/bin/agent-sudo"
            if cmd == "apt-get":
                return "/usr/bin/apt-get"
            return None

        def fake_run_install_ok(argv: list[str], **_kwargs: object) -> object:
            nonlocal bwrap_installed
            if "bubblewrap" in argv:
                bwrap_installed = True
            res = mock.MagicMock()
            res.returncode = 0
            return res

        quorum._BWRAP_CHECKED_PATH = None
        with (
            mock.patch.dict(os.environ, {}, clear=False),
            mock.patch("quorum.shutil.which", side_effect=fake_which_install_ok),
            mock.patch("quorum.subprocess.run", side_effect=fake_run_install_ok) as run_mock,
        ):
            os.environ.pop("QUORUM_DISABLE_BWRAP", None)
            path = quorum.ensure_bwrap()
            self.assertEqual(path, "/usr/bin/bwrap")
            self.assertTrue(run_mock.called)
            called_argv = run_mock.call_args[0][0]
            self.assertIn("bubblewrap", called_argv)

        # 2. Fail-closed (RuntimeError) when bwrap is missing and auto-install fails
        quorum._BWRAP_CHECKED_PATH = None
        with (
            mock.patch.dict(os.environ, {}, clear=False),
            mock.patch("quorum.shutil.which", return_value=None),
        ):
            os.environ.pop("QUORUM_DISABLE_BWRAP", None)
            with self.assertRaisesRegex(RuntimeError, "bubblewrap"):
                quorum.ensure_bwrap()

        # 3. Explicit bypass via QUORUM_DISABLE_BWRAP=1 returns None without error
        quorum._BWRAP_CHECKED_PATH = None
        with mock.patch.dict(os.environ, {"QUORUM_DISABLE_BWRAP": "1"}, clear=False):
            self.assertIsNone(quorum.ensure_bwrap())
        quorum._BWRAP_CHECKED_PATH = None

    def test_parse_model_labels_rejects_unknown_and_duplicates(self) -> None:
        registry = quorum.load_model_registry()
        self.assertEqual(
            quorum.parse_model_labels("gemini,mistral,glm,kimi,qwen,grok,minimax", registry),
            ("gemini", "mistral", "glm", "kimi", "qwen", "grok", "minimax"),
        )
        with self.assertRaisesRegex(ValueError, "unknown model label"):
            quorum.parse_model_labels("gemini,nonexistent", registry)
        with self.assertRaisesRegex(ValueError, "duplicate model label"):
            quorum.parse_model_labels("gemini,gemini", registry)

    def test_run_audit_and_judge_and_eval_hermetic(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            q_file = tmp_path / "question.txt"
            q_file.write_text("Should we use rank-1 or subspace projection?", encoding="utf-8")
            run_dir = tmp_path / "run_out"
            ledger_file = tmp_path / "ledger.jsonl"

            env = {
                "QUORUM_TEST_CMD_gemini": "python3 -c \"print('gemini response')\"",
                "QUORUM_TEST_CMD_mistral": "python3 -c \"print('mistral response')\"",
                "QUORUM_LEDGER_PATH": str(ledger_file),
            }
            with mock.patch.dict(os.environ, env, clear=False):
                rc = quorum.main(
                    ["run", "--models", "gemini,mistral", "--profile", "audit", str(q_file), str(run_dir)]
                )
                self.assertEqual(rc, 0)

                manifest = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
                self.assertEqual(manifest["profile"], "audit")
                self.assertEqual(list(manifest["contributors"].keys()), ["gemini", "mistral"])
                self.assertFalse((run_dir / "concordance.json").exists())

                # Incomplete outcome.md must fail closed before human edits
                self.assertEqual(quorum.main(["eval", str(run_dir)]), 1)
                self.assertFalse(ledger_file.exists())

                # Clerical judge scaffold
                self.assertEqual(quorum.main(["judge", str(run_dir)]), 0)
                concordance = json.loads((run_dir / "concordance.json").read_text(encoding="utf-8"))
                self.assertEqual(concordance["mode"], "clerical_scaffold")
                self.assertEqual(len(concordance["source_documents"]), 2)
                self.assertTrue((run_dir / "synthesis.md").is_file())

                # Complete outcome.md and evaluate into isolated ledger
                (run_dir / "outcome.md").write_text(
                    """# Outcome

Status: accepted
Assessed: 2026-10-27
Key Contributor: mistral

## What Was Useful

Identified off-target neighbor leakage under rank-1 updates.

## What Was Wrong Or Misleading

Initial step-size assumption was overly optimistic.

## Key Insight

Null-space projection over neighbor keys prevents collateral drift.

## Contributor Notes

- gemini: Clear framing of latency tradeoffs.
- mistral: Pinpointed the covariance conditioning issue.

## Follow-Up

Run bounded ablation on 5 development facts.
""",
                    encoding="utf-8",
                )

                self.assertEqual(quorum.main(["eval", str(run_dir)]), 0)
                self.assertTrue(ledger_file.is_file())
                entries = quorum.ledger_entries(ledger_file)
                self.assertEqual(len(entries), 1)
                self.assertEqual(entries[0]["status"], "accepted")
                self.assertEqual(entries[0]["key_contributor"], "mistral")
                self.assertEqual(entries[0]["models"], ["gemini", "mistral"])

                # Duplicate eval for the same run_id must fail closed
                self.assertEqual(quorum.main(["eval", str(run_dir)]), 1)
                self.assertEqual(len(quorum.ledger_entries(ledger_file)), 1)

    def test_panel_profile_and_partial_contributor_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            q_file = tmp_path / "question.txt"
            q_file.write_text("Test partial failure isolation", encoding="utf-8")
            run_dir = tmp_path / "panel_out"

            env = {
                "QUORUM_TEST_CMD_gemini": "python3 -c \"import sys; print('ok'); sys.exit(0)\"",
                "QUORUM_TEST_CMD_glm": "python3 -c \"import sys; print('err'); sys.exit(3)\"",
            }
            with mock.patch.dict(os.environ, env, clear=False):
                rc = quorum.main(
                    ["run", "--models", "gemini,glm", "--profile", "panel", str(q_file), str(run_dir)]
                )
                self.assertEqual(rc, 0)
                manifest = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
                self.assertEqual(manifest["contributors"]["gemini"]["exit_code"], 0)
                self.assertEqual(manifest["contributors"]["glm"]["exit_code"], 3)
                self.assertTrue((run_dir / "concordance.json").is_file())
                self.assertTrue((run_dir / "synthesis.md").is_file())

    def test_all_contributors_failing_returns_nonzero_and_overwrite_requires_force(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            q_file = tmp_path / "question.txt"
            q_file.write_text("Test total failure and overwrite guard", encoding="utf-8")
            run_dir = tmp_path / "fail_out"

            fail_env = {
                "QUORUM_TEST_CMD_gemini": "python3 -c \"import sys; sys.exit(2)\"",
                "QUORUM_TEST_CMD_mistral": "python3 -c \"import sys; sys.exit(4)\"",
            }
            with mock.patch.dict(os.environ, fail_env, clear=False):
                rc = quorum.main(
                    ["run", "--models", "gemini,mistral", str(q_file), str(run_dir)]
                )
                self.assertEqual(rc, 1)

            ok_env = {
                "QUORUM_TEST_CMD_gemini": "python3 -c \"print('ok')\"",
            }
            with mock.patch.dict(os.environ, ok_env, clear=False):
                # Without --force, re-running on existing run_dir fails closed
                self.assertEqual(
                    quorum.main(["run", "--models", "gemini", str(q_file), str(run_dir)]),
                    1,
                )
                # With --force, re-running succeeds
                self.assertEqual(
                    quorum.main(["run", "--force", "--models", "gemini", str(q_file), str(run_dir)]),
                    0,
                )

    def test_repo_tools_preserves_caller_cwd_and_no_tools_isolates_cwd(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            project_dir = tmp_path / "project"
            project_dir.mkdir()
            q_file = tmp_path / "question.txt"
            q_file.write_text("Print working directory", encoding="utf-8")
            run_dir = tmp_path / "cwd_out"

            env = {
                "QUORUM_TEST_CMD_gemini": "python3 -c \"import os; print(os.getcwd())\"",
            }
            old_cwd = Path.cwd()
            try:
                os.chdir(project_dir)
                with mock.patch.dict(os.environ, env, clear=False):
                    rc = quorum.main(["run", "--models", "gemini", str(q_file), str(run_dir)])
                    self.assertEqual(rc, 0)
                    reported_cwd = Path((run_dir / "raw" / "gemini.txt").read_text(encoding="utf-8").strip())
                    self.assertEqual(reported_cwd, project_dir.resolve())

                # Custom no_tools model must still run in an isolated temp directory
                custom_yaml = tmp_path / "custom_models.yaml"
                custom_yaml.write_text(
                    """models:
  isolated:
    provider: google
    model: gemini-4-argon
    command_template: ["pi", "--print", "{prompt}"]
    cost_tier: low
    tool_policy: no_tools
defaults:
  contributors: [isolated]
""",
                    encoding="utf-8",
                )
                iso_run_dir = tmp_path / "iso_out"
                iso_env = {
                    "QUORUM_MODELS_PATH": str(custom_yaml),
                    "QUORUM_TEST_CMD_isolated": "python3 -c \"import os; print(os.getcwd())\"",
                }
                with mock.patch.dict(os.environ, iso_env, clear=False):
                    rc = quorum.main(["run", "--models", "isolated", str(q_file), str(iso_run_dir)])
                    self.assertEqual(rc, 0)
                    iso_cwd = Path((iso_run_dir / "raw" / "isolated.txt").read_text(encoding="utf-8").strip())
                    self.assertNotEqual(iso_cwd, project_dir.resolve())
                    self.assertNotEqual(iso_cwd, iso_run_dir.resolve())
            finally:
                os.chdir(old_cwd)

    def test_round_subcommand_uses_models_registry_and_isolates_failures(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            round_dir = Path(tmp) / "round2"
            round_dir.mkdir()
            (round_dir / "mistral-large-4.prompt.txt").write_text("Challenge A", encoding="utf-8")
            (round_dir / "zai-glm-latest.prompt.txt").write_text("Challenge B", encoding="utf-8")

            env = {
                "QUORUM_TEST_CMD_mistral-large-4": "python3 -c \"print('mistral round2 reply')\"",
                "QUORUM_TEST_CMD_zai-glm-latest": "python3 -c \"print('glm round2 reply')\"",
            }
            with mock.patch.dict(os.environ, env, clear=False):
                rc = quorum.main(["round", str(round_dir)])
                self.assertEqual(rc, 0)
                self.assertIn(
                    "mistral round2 reply",
                    (round_dir / "mistral-large-4.txt").read_text(encoding="utf-8"),
                )
                self.assertIn(
                    "glm round2 reply",
                    (round_dir / "zai-glm-latest.txt").read_text(encoding="utf-8"),
                )
                self.assertIn(
                    "rc=0",
                    (round_dir / ".mistral-large-4.status").read_text(encoding="utf-8"),
                )

    def test_gemini_fallback_on_quota_or_nonzero_exit_is_explicitly_traced(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            q_file = tmp_path / "question.txt"
            q_file.write_text("Test quota fallback from gemini-4-argon to gemini-3.8-flash", encoding="utf-8")
            run_dir = tmp_path / "fallback_out"

            env = {
                "QUORUM_TEST_CMD_gemini": "python3 -c \"import sys; print('429 RESOURCE_EXHAUSTED: quota exceeded'); sys.exit(1)\"",
                "QUORUM_TEST_FALLBACK_CMD_gemini": "python3 -c \"print('gemini-3.8-flash fallback response')\"",
            }
            with mock.patch.dict(os.environ, env, clear=False):
                rc = quorum.main(["run", "--models", "gemini", str(q_file), str(run_dir)])
                self.assertEqual(rc, 0)
                raw_text = (run_dir / "raw" / "gemini.txt").read_text(encoding="utf-8")
                self.assertIn("gemini-3.8-flash fallback response", raw_text)
                primary_failed = (run_dir / "raw" / "gemini.primary_failed.txt").read_text(encoding="utf-8")
                self.assertIn("429 RESOURCE_EXHAUSTED", primary_failed)
                status_text = (run_dir / "statuses" / "gemini.status").read_text(encoding="utf-8")
                self.assertIn("fallback=gemini-3.8-flash", status_text)
                manifest = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
                g_entry = manifest["contributors"]["gemini"]
                self.assertTrue(g_entry["fallback_used"])
                self.assertEqual(g_entry["requested_model"], "gemini-4-argon")
                self.assertEqual(g_entry["model"], "gemini-3.8-flash")
                self.assertEqual(g_entry["primary_exit_code"], 1)

    def test_coms_net_contributor_spec_handles_hyphenated_labels(self) -> None:
        import subprocess

        script = quorum.REPO_ROOT / "quorum-coms-net.sh"
        extract_cmd = (
            "bash -c '"
            "eval \"$(sed -n \"/^contributor_spec()/,/^}/p\" "
            + str(script)
            + ")\"; "
            "contributor_spec gemini; "
            "contributor_spec codex; "
            "contributor_spec mistral-large-4; "
            "contributor_spec zai-glm-latest; "
            "contributor_spec kimi; "
            "contributor_spec qwen; "
            "contributor_spec grok; "
            "contributor_spec minimax; "
            "QUORUM_CONTRIB_mistral_large_4=custom/chonk contributor_spec mistral-large-4'"
        )
        proc = subprocess.run(extract_cmd, shell=True, check=True, capture_output=True, text=True)
        lines = proc.stdout.strip().splitlines()
        self.assertEqual(
            lines,
            [
                "google/gemini-4-argon",
                "openai-codex/gpt-6.1-sol",
                "mistral/mistral-large-4",
                "mistral/zai-glm-latest",
                "openrouter/moonshotai/kimi-k3.1-pro",
                "openrouter/qwen/qwen3.8-max-0902",
                "openrouter/x-ai/grok-4.7",
                "openrouter/minimax/minimax-m3",
                "custom/chonk",
            ],
        )


if __name__ == "__main__":
    unittest.main()
