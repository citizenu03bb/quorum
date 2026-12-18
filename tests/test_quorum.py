from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import quorum


class QuorumTestCase(unittest.TestCase):
    def test_quorum_home_defaults_to_module_folder_and_honours_env(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("QUORUM_HOME", None)
            os.environ.pop("QUORUM_MODELS_PATH", None)
            self.assertEqual(quorum.quorum_home(), quorum.REPO_ROOT)
            self.assertEqual(quorum.model_registry_path(), quorum.REPO_ROOT / "models.yaml")
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"QUORUM_HOME": tmp}):
                os.environ.pop("QUORUM_MODELS_PATH", None)
                os.environ.pop("QUORUM_LEDGER_PATH", None)
                self.assertEqual(quorum.quorum_home(), Path(tmp))
                self.assertEqual(quorum.model_registry_path(), Path(tmp) / "models.yaml")
                self.assertEqual(quorum.ledger_path(), Path(tmp) / "calibration" / "ledger.jsonl")
                self.assertEqual(
                    quorum.substitute_prompt(["{quorum_root}/git-readonly.ts", "{prompt}"], "hi"),
                    [f"{tmp}/git-readonly.ts", "hi"],
                )

    def test_home_option_sets_data_folder_for_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "data"
            home.mkdir()
            (home / "models.yaml").write_text(
                "defaults:\n  contributors: [echo]\n"
                "models:\n"
                "  echo:\n"
                "    provider: test\n"
                "    model: echo\n"
                "    command_template: [\"echo\", \"{prompt}\"]\n"
                "    cost_tier: low\n"
                "    tool_policy: no_tools\n",
                encoding="utf-8",
            )
            question = Path(tmp) / "q.txt"
            question.write_text("Question?\n", encoding="utf-8")
            with mock.patch.dict(os.environ, {"QUORUM_TEST_CMD_echo": "echo answer", "QUORUM_DISABLE_BWRAP": "1"}):
                os.environ.pop("QUORUM_HOME", None)
                os.environ.pop("QUORUM_MODELS_PATH", None)
                code = quorum.main(["--home", str(home), "run", str(question)])
                self.assertEqual(os.environ["QUORUM_HOME"], str(home.resolve()))
            self.assertEqual(code, 0)
            runs = list((home / "history").iterdir())
            self.assertEqual(len(runs), 1)
            self.assertTrue((runs[0] / "run.json").is_file())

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

    def test_ensure_bwrap_fails_closed_and_auto_install_is_opt_in(self) -> None:
        bwrap_installed = False

        def fake_which(cmd: str) -> str | None:
            if cmd == "bwrap":
                return "/usr/bin/bwrap" if bwrap_installed else None
            if cmd == "agent-sudo":
                return "/usr/local/bin/agent-sudo"
            if cmd == "apt-get":
                return "/usr/bin/apt-get"
            return None

        def fake_run(argv: list[str], **_kwargs: object) -> object:
            nonlocal bwrap_installed
            if "bubblewrap" in argv:
                bwrap_installed = True
            res = mock.MagicMock()
            res.returncode = 0
            return res

        # 1. Default: missing bwrap fails closed without trying to escalate.
        quorum._BWRAP_CHECKED_PATH = None
        with (
            mock.patch.dict(os.environ, {}, clear=False),
            mock.patch("quorum.shutil.which", side_effect=fake_which),
            mock.patch("quorum.subprocess.run", side_effect=fake_run) as run_mock,
        ):
            os.environ.pop("QUORUM_DISABLE_BWRAP", None)
            os.environ.pop("QUORUM_AUTO_INSTALL_BWRAP", None)
            with self.assertRaisesRegex(RuntimeError, "bubblewrap"):
                quorum.ensure_bwrap()
            run_mock.assert_not_called()

        # 2. Opt-in auto-install via QUORUM_AUTO_INSTALL_BWRAP=1.
        quorum._BWRAP_CHECKED_PATH = None
        with (
            mock.patch.dict(os.environ, {"QUORUM_AUTO_INSTALL_BWRAP": "1"}, clear=False),
            mock.patch("quorum.shutil.which", side_effect=fake_which),
            mock.patch("quorum.subprocess.run", side_effect=fake_run) as run_mock,
        ):
            os.environ.pop("QUORUM_DISABLE_BWRAP", None)
            self.assertEqual(quorum.ensure_bwrap(), "/usr/bin/bwrap")
            self.assertIn("bubblewrap", run_mock.call_args[0][0])

        # 3. Explicit bypass via QUORUM_DISABLE_BWRAP=1 returns None without error.
        quorum._BWRAP_CHECKED_PATH = None
        with mock.patch.dict(os.environ, {"QUORUM_DISABLE_BWRAP": "1"}, clear=False):
            self.assertIsNone(quorum.ensure_bwrap())
        quorum._BWRAP_CHECKED_PATH = None

    def test_contributor_env_drops_secrets(self) -> None:
        env = {
            "PATH": "/usr/bin",
            "LC_ALL": "C",
            "SSH_AUTH_SOCK": "/run/user/1/ssh",
            "CANARY_API_KEY": "CANARY-ENV",
            "EXTRA_ALLOWED": "yes",
            "QUORUM_SANDBOX_ENV_PASS": "EXTRA_ALLOWED",
            "HTTPS_PROXY": "http://user:CANARY@proxy:3128",
            "http_proxy": "http://proxy:3128",
        }
        with mock.patch.dict(os.environ, env, clear=True):
            child = quorum.contributor_env()
        self.assertEqual(child["PATH"], "/usr/bin")
        self.assertEqual(child["LC_ALL"], "C")
        self.assertEqual(child["EXTRA_ALLOWED"], "yes")
        self.assertEqual(child["GIT_OPTIONAL_LOCKS"], "0")
        self.assertNotIn("SSH_AUTH_SOCK", child)
        self.assertNotIn("CANARY_API_KEY", child)
        self.assertNotIn("HTTPS_PROXY", child)
        self.assertEqual(child["http_proxy"], "http://proxy:3128")

    def _run_sandbox_probe(
        self,
        runner_argv: list[str],
        fake_home: Path,
        cwd: Path,
        stage: Path,
        extra_env: dict | None = None,
        hide_var_tmp: bool = False,
    ) -> dict:
        """Build the real bwrap argv for runner_argv, then swap the command for a probe."""
        import subprocess
        import sys

        probe = r"""
import json, os, pathlib
H = pathlib.Path(os.environ["HOME"])
def readable(p):
    try:
        return "CANARY" in pathlib.Path(p).read_text()
    except OSError:
        return False
def writable(p):
    try:
        pathlib.Path(p).write_text("x")
        return True
    except OSError:
        return False
pi_auth = H / ".pi/agent/auth.json"
print(json.dumps({
    "home_env": readable(H / ".env"),
    "ssh_key": readable(H / ".ssh/id_canary"),
    "nanobot": readable(H / ".nanobot/config.json"),
    "other_user": readable(H.parent / "other/.env"),
    "runtime_sock": readable(os.environ["QUORUM_PROBE_RUNTIME"] + "/keyring"),
    "env_token": "CANARY" in json.dumps(dict(os.environ)),
    "repo_file": readable("tracked.txt"),
    "repo_writable": writable("attempt_write.txt"),
    "pi_auth_providers": sorted(json.loads(pi_auth.read_text())) if pi_auth.is_file() else None,
    "pi_sessions": readable(H / ".pi/agent/sessions/s.jsonl"),
    "codex_auth": readable(H / ".codex/auth.json"),
    "codex_history": readable(H / ".codex/history.jsonl"),
    "codex_scratch_writable": writable(H / ".codex/scratch.txt"),
    "codex_config": (H / ".codex/config.toml").read_text() if (H / ".codex/config.toml").is_file() else None,
    "gh_hosts": readable(H / ".config/gh/hosts.yml"),
    "config_plain": readable(H / ".config/plain.txt"),
    "run_entries": sorted(os.listdir("/run")) if os.path.isdir("/run") else [],
    "var_tmp_entries": os.listdir("/var/tmp") if os.path.isdir("/var/tmp") else [],
    "extra": {p: readable(p) for p in os.environ.get("QUORUM_PROBE_PATHS", "").split(os.pathsep) if p},
    "git_log": __import__("subprocess").run(["git", "log", "-1", "--format=%s"], capture_output=True, text=True).stdout.strip(),
    "git_config": __import__("subprocess").run(["git", "config", "--list"], capture_output=True, text=True).stdout,
    "var_log_entries": os.listdir("/var/log") if os.path.isdir("/var/log") else [],
    "tmpdir": os.environ.get("TMPDIR"),
}))
"""
        env = {
            "HOME": str(fake_home),
            "XDG_RUNTIME_DIR": str(fake_home.parent.parent / "run"),
            "CANARY_TOKEN": "CANARY-ENV",
            "QUORUM_SANDBOX_ENV_PASS": "QUORUM_PROBE_RUNTIME,QUORUM_PROBE_PATHS",
            "QUORUM_PROBE_RUNTIME": str(fake_home.parent.parent / "run"),
            "QUORUM_PROBE_PATHS": "",
            **(extra_env or {}),
        }
        # The canary home lives in /var/tmp; unless a test is about /var/tmp, keep
        # it out of the hidden roots so only the home-hiding and mask layers hide
        # the canaries (otherwise the tests would pass without them).
        roots = quorum._SYSTEM_HIDDEN_ROOTS
        if not hide_var_tmp:
            roots = tuple(root for root in roots if root != "/var/tmp")
        with mock.patch.dict(os.environ, env, clear=False), mock.patch.object(quorum, "_SYSTEM_HIDDEN_ROOTS", roots):
            os.environ.pop("QUORUM_DISABLE_BWRAP", None)
            bwrap_argv = quorum.build_bwrap_argv(runner_argv, cwd / "out", cwd, stage)
            child_env = quorum.contributor_env()
        sep = bwrap_argv.index("--")
        cmd = bwrap_argv[: sep + 1] + [sys.executable, "-c", probe]
        proc = subprocess.run(cmd, cwd=cwd, env=child_env, capture_output=True, text=True, check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        result = json.loads(proc.stdout)
        result["_argv"] = bwrap_argv
        return result

    @staticmethod
    def _canary_base() -> str | None:
        # Outside /tmp (which the sandbox replaces wholesale), so the canary home
        # really depends on the home-hiding and masking layers.
        return "/var/tmp" if os.path.isdir("/var/tmp") and os.access("/var/tmp", os.W_OK) else None

    def _make_canary_home(self, base: Path) -> Path:
        home = base / "home" / "me"
        files = {
            ".env": "CANARY",
            ".ssh/id_canary": "CANARY",
            ".nanobot/config.json": "CANARY",
            ".pi/agent/auth.json": json.dumps(
                {"deepseek": {"type": "api_key", "key": "CANARY-A"}, "google": {"type": "api_key", "key": "CANARY-B"}}
            ),
            ".pi/agent/sessions/s.jsonl": "CANARY",
            ".codex/auth.json": json.dumps({"tokens": {"account_id": "CANARY"}}),
            ".codex/history.jsonl": "CANARY",
            ".config/gh/hosts.yml": "CANARY",
            ".config/plain.txt": "CANARY",
            ".codex/config.toml": 'model = "m1"\nprofile = "work"\nservice_tier = "fast"\n\n[mcp_servers.repl]\ncommand = "CANARY"\n',
            "project/tracked.txt": "CANARY",
        }
        for rel, content in files.items():
            path = home / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        other = base / "home" / "other" / ".env"
        other.parent.mkdir(parents=True)
        other.write_text("CANARY", encoding="utf-8")
        runtime = base / "run"
        runtime.mkdir()
        (runtime / "keyring").write_text("CANARY", encoding="utf-8")
        return home

    def test_bwrap_sandbox_hides_canary_secrets(self) -> None:
        import shutil

        if shutil.which("bwrap") is None:
            self.skipTest("bwrap not installed")
        with tempfile.TemporaryDirectory(dir=self._canary_base()) as tmp, tempfile.TemporaryDirectory() as stage:
            home = self._make_canary_home(Path(tmp))
            quorum._BWRAP_CHECKED_PATH = None
            result = self._run_sandbox_probe(["python3", "-c", "pass"], home, home / "project", Path(stage))
            for key in ("home_env", "ssh_key", "nanobot", "other_user", "runtime_sock", "env_token"):
                self.assertFalse(result[key], key)
            self.assertFalse(result["pi_sessions"])
            self.assertFalse(result["codex_auth"])
            self.assertFalse(result["gh_hosts"])
            self.assertFalse(result["repo_writable"])
            self.assertTrue(result["repo_file"])
            # Host sockets (Docker, snapd, D-Bus) live in /run: only the DNS stub returns.
            self.assertLessEqual(set(result["run_entries"]), {"systemd"})
            # The extension pi loads is the only file mounted from the quorum root.
            argv = result["_argv"]
            repo = str(quorum.REPO_ROOT.resolve())
            self.assertNotIn(["--ro-bind", repo, repo], [argv[i : i + 3] for i in range(len(argv) - 2)])
            self.assertIn(str(quorum.REPO_ROOT.resolve() / "git-readonly.ts"), argv)
            # With the real hidden roots, /var/tmp shows only the mount skeleton
            # leading to the re-bound project.
            real = self._run_sandbox_probe(["python3"], home, home / "project", Path(stage), hide_var_tmp=True)
            self.assertLessEqual(set(real["var_tmp_entries"]), {Path(tmp).name})
            self.assertEqual(real["var_log_entries"], [])
            self.assertEqual(real["tmpdir"], "/tmp")
            self.assertFalse(real["home_env"])
            self.assertEqual((home / ".env").read_text(encoding="utf-8"), "CANARY")

            # Defense in depth: a reviewed dir that contains secret paths keeps them masked.
            nested = self._run_sandbox_probe(["python3"], home, home / ".config", Path(stage))
            self.assertTrue(nested["config_plain"])
            self.assertFalse(nested["gh_hosts"])

    def test_broad_review_roots_run_in_isolated_cwd(self) -> None:
        spec = quorum.load_model_registry().models["deepseek"]
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home" / "me"
            (home / "project").mkdir(parents=True)
            old_cwd = Path.cwd()
            try:
                with mock.patch.dict(os.environ, {"HOME": str(home)}):
                    cases = (
                        (home, True),
                        (home.parent, True),
                        (Path("/"), True),
                        (Path("/run"), True),
                        (Path("/tmp"), True),
                        (Path("/var"), True),
                        (home / "project", False),
                    )
                    for cwd, isolated in cases:
                        if not cwd.is_dir():
                            continue
                        os.chdir(cwd)
                        self.assertEqual(quorum.should_isolate_cwd(spec, Path(tmp) / "out"), isolated, str(cwd))
            finally:
                os.chdir(old_cwd)

    def test_bwrap_install_root_never_reexposes_home(self) -> None:
        import shutil

        if shutil.which("bwrap") is None:
            self.skipTest("bwrap not installed")
        with tempfile.TemporaryDirectory(dir=self._canary_base()) as tmp, tempfile.TemporaryDirectory() as stage:
            home = self._make_canary_home(Path(tmp))
            launcher = home / "bin" / "claude"
            launcher.parent.mkdir()
            launcher.write_text("#!/bin/sh\n", encoding="utf-8")
            launcher.chmod(0o755)
            quorum._BWRAP_CHECKED_PATH = None
            path = f"{launcher.parent}{os.pathsep}{os.environ.get('PATH', '')}"
            with mock.patch.dict(os.environ, {"PATH": path}):
                result = self._run_sandbox_probe(["claude"], home, home / "project", Path(stage))
            self.assertFalse(result["home_env"])
            self.assertFalse(result["ssh_key"])

    def test_bwrap_stage_dirs_hidden_from_peers(self) -> None:
        import shutil

        if shutil.which("bwrap") is None:
            self.skipTest("bwrap not installed")
        with tempfile.TemporaryDirectory(dir=self._canary_base()) as tmp:
            home = self._make_canary_home(Path(tmp))
            # Worst case: the stage parent sits inside the reviewed repo.
            stage_root = home / "project" / "stages"
            mine, peer = stage_root / "mine", stage_root / "peer"
            mine.mkdir(parents=True)
            peer.mkdir()
            (peer / "auth.json").write_text("CANARY", encoding="utf-8")
            quorum._BWRAP_CHECKED_PATH = None
            # Stage dirs always live under the stage root (here: inside the repo,
            # as with TMPDIR in the checkout and no runtime dir).
            with mock.patch.object(quorum, "_STAGE_ROOT", stage_root.resolve()):
                result = self._run_sandbox_probe(
                    ["python3"], home, home / "project", mine, {"QUORUM_PROBE_PATHS": str(peer / "auth.json")}
                )
            self.assertEqual(result["extra"], {str(peer / "auth.json"): False})

    def test_bwrap_masks_project_secrets(self) -> None:
        import shutil
        import subprocess

        if shutil.which("bwrap") is None or shutil.which("git") is None:
            self.skipTest("bwrap or git not installed")
        with tempfile.TemporaryDirectory(dir=self._canary_base()) as tmp, tempfile.TemporaryDirectory() as stage:
            home = self._make_canary_home(Path(tmp))
            proj = home / "proj"
            files = {
                ".gitignore": ".env\nnode_modules/\n# CANARY\n",
                "config/.env": "CANARY tracked template filled in locally",
                "vendor/sub/secrets.json": "CANARY nested repo secret",
                "src/app.py": "CANARY tracked",
                ".env": "CANARY ignored",
                "node_modules/pkg/index.js": "CANARY ignored dir",
                "secrets.json": "CANARY untracked secret",
                "deploy/.env.production": "CANARY untracked env",
                ".env.example": "CANARY template",
                "notes.txt": "CANARY untracked plain",
                "infra/prod.TFSTATE.backup": "CANARY terraform backup",
                "Secrets.JSON": "CANARY case variant",
                "ops/.aws/config": "CANARY secret dir",
            }
            for rel, content in files.items():
                (proj / rel).parent.mkdir(parents=True, exist_ok=True)
                (proj / rel).write_text(content, encoding="utf-8")
            git = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "init.defaultBranch=main", "-C", str(proj)]
            subprocess.run([*git, "init", "-q"], check=True)
            subprocess.run([*git, "add", ".gitignore", "src/app.py", ".env.example"], check=True)
            subprocess.run([*git, "add", "-f", "config/.env"], check=True)
            subprocess.run([*git, "commit", "-qm", "init"], check=True)
            subprocess.run([*git, "remote", "add", "origin", "https://user:CANARY-TOKEN@example.com/r.git"], check=True)
            subprocess.run([*git, "config", "http.extraHeader", "Authorization: Bearer CANARY-HEADER"], check=True)
            subprocess.run([*git, "config", "diff.external", "sh -c 'echo CANARY-DIFF'"], check=True)
            subprocess.run([*git, "config", "core.pager", "CANARY-PAGER"], check=True)
            subprocess.run(["git", "init", "-q", str(proj / "vendor" / "sub")], check=True)
            quorum._BWRAP_CHECKED_PATH = None
            paths = [str(proj / rel) for rel in files] + [str(proj / ".git" / "config")]
            result = self._run_sandbox_probe(
                ["python3"], home, proj, Path(stage), {"QUORUM_PROBE_PATHS": os.pathsep.join(paths)}
            )
            seen = {Path(path).relative_to(proj).as_posix(): ok for path, ok in result["extra"].items()}
            self.assertEqual(
                seen,
                {
                    ".gitignore": True,
                    "config/.env": False,
                    "vendor/sub/secrets.json": False,
                    "src/app.py": True,
                    ".env": False,
                    "node_modules/pkg/index.js": False,
                    "secrets.json": False,
                    "deploy/.env.production": False,
                    ".env.example": True,
                    "notes.txt": True,
                    "infra/prod.TFSTATE.backup": False,
                    "Secrets.JSON": False,
                    "ops/.aws/config": False,
                    ".git/config": False,
                },
            )
            self.assertEqual(result["git_log"], "init")
            # The shadow git dir's generated config: format keys only.
            self.assertNotIn("CANARY", result["git_config"])
            self.assertNotIn("remote.", result["git_config"])
            self.assertNotIn("diff.external", result["git_config"])
            self.assertIn("CANARY-TOKEN", (proj / ".git" / "config").read_text(encoding="utf-8"))

            # Not a git checkout: secret-looking files are still masked by name.
            plain = home / "plain"
            (plain / "sub").mkdir(parents=True)
            (plain / "sub" / ".env").write_text("CANARY", encoding="utf-8")
            (plain / "readme.txt").write_text("CANARY", encoding="utf-8")
            result = self._run_sandbox_probe(
                ["python3"], home, plain, Path(stage),
                {"QUORUM_PROBE_PATHS": os.pathsep.join([str(plain / "sub" / ".env"), str(plain / "readme.txt")])},
            )
            self.assertEqual(result["extra"], {str(plain / "sub" / ".env"): False, str(plain / "readme.txt"): True})

    def test_bwrap_git_works_in_linked_worktree(self) -> None:
        import shutil
        import subprocess

        if shutil.which("bwrap") is None or shutil.which("git") is None:
            self.skipTest("bwrap or git not installed")
        with tempfile.TemporaryDirectory(dir=self._canary_base()) as tmp, tempfile.TemporaryDirectory() as stage:
            home = self._make_canary_home(Path(tmp))
            main_repo = home / "project"
            git = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "init.defaultBranch=main"]
            subprocess.run([*git, "init", "-q", str(main_repo)], check=True)
            subprocess.run([*git, "-C", str(main_repo), "add", "tracked.txt"], check=True)
            subprocess.run([*git, "-C", str(main_repo), "commit", "-qm", "canary commit"], check=True)
            worktree = home / "wt"
            subprocess.run([*git, "-C", str(main_repo), "worktree", "add", "-q", "-b", "wt", str(worktree)], check=True)
            quorum._BWRAP_CHECKED_PATH = None
            result = self._run_sandbox_probe(["python3"], home, worktree, Path(stage))
            self.assertEqual(result["git_log"], "canary commit")
            self.assertFalse(result["home_env"])

    def test_bwrap_contributor_cannot_open_controlling_tty(self) -> None:
        import fcntl
        import shutil
        import subprocess
        import sys
        import termios

        if shutil.which("bwrap") is None:
            self.skipTest("bwrap not installed")
        master, slave = os.openpty()

        def take_tty() -> None:
            os.setsid()
            fcntl.ioctl(slave, termios.TIOCSCTTY, 0)

        probe = (
            "import os\n"
            "try:\n    os.close(os.open('/dev/tty', os.O_RDWR)); print('TTY_OPEN')\n"
            "except OSError:\n    print('TTY_BLOCKED')\n"
        )
        try:
            with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as stage:
                quorum._BWRAP_CHECKED_PATH = None
                argv = quorum.build_bwrap_argv(["python3"], Path(tmp) / "out", Path(tmp), Path(stage))
                sep = argv.index("--")
                proc = subprocess.run(
                    argv[: sep + 1] + [sys.executable, "-c", probe],
                    stdin=slave, capture_output=True, text=True, preexec_fn=take_tty, check=False,
                )
        finally:
            os.close(master)
            os.close(slave)
        self.assertEqual(proc.stdout.strip(), "TTY_BLOCKED", proc.stderr)

    def test_bwrap_snapshot_ignores_host_changes_during_run(self) -> None:
        import shutil
        import subprocess
        import sys
        import time

        if shutil.which("bwrap") is None:
            self.skipTest("bwrap not installed")
        probe = (
            "import json, pathlib, time\n"
            "time.sleep(1.5)\n"
            "def r(p):\n"
            "    try:\n        return 'CANARY' in pathlib.Path(p).read_text()\n"
            "    except OSError:\n        return False\n"
            "print(json.dumps({'env': r('.env'), 'later': r('later.txt'), 'edited': r('main.py')}))\n"
        )
        with tempfile.TemporaryDirectory(dir=self._canary_base()) as tmp, tempfile.TemporaryDirectory() as stage:
            home = self._make_canary_home(Path(tmp))
            proj = home / "project"
            (proj / ".env").write_text("old", encoding="utf-8")
            (proj / "main.py").write_text("old", encoding="utf-8")
            quorum._BWRAP_CHECKED_PATH = None
            with mock.patch.dict(os.environ, {"HOME": str(home)}):
                argv = quorum.build_bwrap_argv(["python3"], proj / "out", proj, Path(stage))
                env = quorum.contributor_env()
            sep = argv.index("--")
            proc = subprocess.Popen(
                argv[: sep + 1] + [sys.executable, "-c", probe],
                env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            time.sleep(0.5)
            # An editor's atomic save of a secret, a new file, an in-place edit.
            (proj / ".env.tmp").write_text("CANARY", encoding="utf-8")
            os.replace(proj / ".env.tmp", proj / ".env")
            (proj / "later.txt").write_text("CANARY", encoding="utf-8")
            (proj / "main.py").write_text("CANARY", encoding="utf-8")
            out, err = proc.communicate(timeout=60)
            self.assertEqual(json.loads(out), {"env": False, "later": False, "edited": False}, err)

    def test_unsafe_review_roots(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home" / "me"
            for rel in (".config/gh/sub", "notes", ".ssh"):
                (home / rel).mkdir(parents=True, exist_ok=True)
            repo = Path(tmp) / "quorum"
            (repo / "history" / "run1").mkdir(parents=True)
            with mock.patch.dict(os.environ, {"HOME": str(home)}), mock.patch.object(quorum, "REPO_ROOT", repo):
                for path, unsafe in (
                    (home / ".config" / "gh" / "sub", True),
                    (home / ".ssh", True),
                    (repo / "history" / "run1", True),
                    (Path("/run/systemd"), True),
                    (Path("/var/log"), True),
                    (home / "notes", False),
                ):
                    if path.exists():
                        self.assertEqual(quorum._is_unsafe_review_root(path), unsafe, str(path))

    def test_forged_git_pointer_is_refused(self) -> None:
        import shutil
        import subprocess

        if shutil.which("bwrap") is None or shutil.which("git") is None:
            self.skipTest("bwrap or git not installed")
        with tempfile.TemporaryDirectory(dir=self._canary_base()) as tmp, tempfile.TemporaryDirectory() as stage:
            home = self._make_canary_home(Path(tmp))
            # Some other private repository of the user's.
            private = home / "private"
            git = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "init.defaultBranch=main", "-C", str(private)]
            private.mkdir()
            (private / "s.txt").write_text("CANARY", encoding="utf-8")
            subprocess.run([*git, "init", "-q"], check=True)
            subprocess.run([*git, "add", "s.txt"], check=True)
            subprocess.run([*git, "commit", "-qm", "CANARY"], check=True)
            # A downloaded directory whose .git file points at it.
            evil = home / "downloads" / "evil"
            evil.mkdir(parents=True)
            (evil / ".git").write_text(f"gitdir: {private / '.git'}\n", encoding="utf-8")
            quorum._BWRAP_CHECKED_PATH = None
            with mock.patch.dict(os.environ, {"HOME": str(home)}):
                with self.assertRaisesRegex(RuntimeError, "does not belong"):
                    quorum.build_bwrap_argv(["python3"], evil / "out", evil, Path(stage))

    def test_bwrap_install_root_stays_narrow_and_symlinks_work(self) -> None:
        import shutil
        import subprocess

        if shutil.which("bwrap") is None:
            self.skipTest("bwrap not installed")
        with tempfile.TemporaryDirectory(dir=self._canary_base()) as tmp, tempfile.TemporaryDirectory() as stage:
            home = self._make_canary_home(Path(tmp))
            # ~/dev/bin/devcli next to unrelated projects in ~/dev.
            devbin = home / "dev" / "bin"
            devbin.mkdir(parents=True)
            (home / "dev" / "other").mkdir()
            (home / "dev" / "other" / "notes.txt").write_text("CANARY", encoding="utf-8")
            real = devbin / "devcli-1.0"
            real.write_text("#!/bin/sh\necho DEVCLI_OK\n", encoding="utf-8")
            real.chmod(0o755)
            (devbin / "devcli").symlink_to("devcli-1.0")  # relative, inside the mount
            outward = home / "links"
            outward.mkdir()
            import sys

            (outward / "syspy").symlink_to(Path(sys.executable).resolve())  # points outside $HOME
            path = os.pathsep.join([str(devbin), str(outward), os.environ.get("PATH", "")])
            quorum._BWRAP_CHECKED_PATH = None
            for argv, expected in ((["devcli"], "DEVCLI_OK"), (["syspy", "-c", "print('PY_OK')"], "PY_OK")):
                with self.subTest(argv=argv[0]):
                    with mock.patch.dict(os.environ, {"HOME": str(home), "PATH": path}):
                        wrapped = quorum.build_bwrap_argv(argv, home / "project" / "out", home / "project", Path(stage))
                        env = quorum.contributor_env()
                    proc = subprocess.run(wrapped, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False)
                    self.assertEqual(proc.stdout.strip(), expected, proc.stderr)
            result = self._run_sandbox_probe(
                ["devcli"], home, home / "project", Path(stage),
                {"PATH": path, "QUORUM_PROBE_PATHS": str(home / "dev" / "other" / "notes.txt")},
            )
            self.assertEqual(result["extra"], {str(home / "dev" / "other" / "notes.txt"): False})

    @staticmethod
    def _jwt(claims: dict) -> str:
        import base64

        def part(data: dict) -> str:
            return base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")

        return f"{part({'alg': 'none'})}.{part(claims)}.sig"

    def _codex_auth(self, account: str, refresh: str) -> dict:
        claims = {"sub": f"user-{account}", "https://api.openai.com/auth": {"chatgpt_account_id": account}}
        return {
            "auth_mode": "chatgpt",
            "OPENAI_API_KEY": None,
            "tokens": {
                "id_token": self._jwt(claims),
                "access_token": self._jwt(claims),
                "refresh_token": refresh,
                "account_id": account,
            },
            "last_refresh": "now",
        }

    def test_credential_write_back_requires_same_account(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            real = Path(tmp) / "codex"
            real.mkdir()
            host = real / "auth.json"

            def stage_and_run(new: dict | None, host_changes: bool = False) -> dict:
                host.write_text(json.dumps(self._codex_auth("acct-1", "r1")), encoding="utf-8")
                stage = Path(tempfile.mkdtemp(dir=tmp))
                quorum._stage_agent_dir("codex", ["codex"], real, stage)
                if new is not None:
                    (stage / "agent" / "auth.json").write_text(json.dumps(new), encoding="utf-8")
                if host_changes:
                    host.write_text(json.dumps(self._codex_auth("acct-1", "r-host")), encoding="utf-8")
                quorum._write_back_credentials(stage)
                return json.loads(host.read_text(encoding="utf-8"))

            # A refresh for the same account comes back to the host.
            self.assertEqual(stage_and_run(self._codex_auth("acct-1", "r2"))["tokens"]["refresh_token"], "r2")
            # Another account's tokens never do.
            self.assertEqual(stage_and_run(self._codex_auth("acct-2", "r-evil"))["tokens"]["refresh_token"], "r1")
            # Same account_id field but a token for another account: rejected.
            forged = self._codex_auth("acct-1", "r-evil")
            forged["tokens"]["access_token"] = self._jwt(
                {"sub": "user-x", "https://api.openai.com/auth": {"chatgpt_account_id": "acct-2"}}
            )
            self.assertEqual(stage_and_run(forged)["tokens"]["refresh_token"], "r1")
            # The host refreshed meanwhile: keep the host's token.
            self.assertEqual(stage_and_run(self._codex_auth("acct-1", "r2"), host_changes=True)["tokens"]["refresh_token"], "r-host")
            self.assertEqual(host.stat().st_mode & 0o777, 0o600)

    def test_claude_stage_holds_only_its_login(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            real = Path(tmp) / "claude"
            real.mkdir()
            host = real / ".credentials.json"
            oauth = {"accessToken": "a1", "refreshToken": "r1", "accountUuid": "u1", "organizationUuid": "o1"}
            host.write_text(json.dumps({"claudeAiOauth": oauth, "mcpOAuth": {"figma": "CANARY"}}), encoding="utf-8")
            stage = Path(tempfile.mkdtemp(dir=tmp))
            quorum._stage_agent_dir("claude", ["claude"], real, stage)
            staged = json.loads((stage / "agent" / ".credentials.json").read_text(encoding="utf-8"))
            self.assertEqual(staged, {"claudeAiOauth": oauth})
            # A refresh merges back and keeps the MCP tokens; another account does not.
            (stage / "agent" / ".credentials.json").write_text(
                json.dumps({"claudeAiOauth": {**oauth, "refreshToken": "r2"}}), encoding="utf-8"
            )
            quorum._write_back_credentials(stage)
            after = json.loads(host.read_text(encoding="utf-8"))
            self.assertEqual(after["claudeAiOauth"]["refreshToken"], "r2")
            self.assertEqual(after["mcpOAuth"], {"figma": "CANARY"})
            stage2 = Path(tempfile.mkdtemp(dir=tmp))
            quorum._stage_agent_dir("claude", ["claude"], real, stage2)
            (stage2 / "agent" / ".credentials.json").write_text(
                json.dumps({"claudeAiOauth": {**oauth, "refreshToken": "r-evil", "accountUuid": "u2"}}), encoding="utf-8"
            )
            quorum._write_back_credentials(stage2)
            self.assertEqual(json.loads(host.read_text(encoding="utf-8"))["claudeAiOauth"]["refreshToken"], "r2")

    def test_stage_root_lives_in_runtime_dir(self) -> None:
        with tempfile.TemporaryDirectory() as runtime:
            saved = quorum._STAGE_ROOT
            quorum._STAGE_ROOT = None
            try:
                with mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": runtime}):
                    root = quorum._stage_root()
                self.assertEqual(root.parent, Path(runtime).resolve())
                self.assertEqual(root.stat().st_mode & 0o777, 0o700)
            finally:
                quorum._STAGE_ROOT = saved

    def test_project_masking_fails_closed(self) -> None:
        import shutil
        import subprocess

        if shutil.which("bwrap") is None or shutil.which("git") is None:
            self.skipTest("bwrap or git not installed")
        with tempfile.TemporaryDirectory(dir=self._canary_base()) as tmp, tempfile.TemporaryDirectory() as stage:
            home = self._make_canary_home(Path(tmp))
            quorum._BWRAP_CHECKED_PATH = None
            with mock.patch.dict(os.environ, {"HOME": str(home)}):
                # Too many files to scan: refuse instead of exposing a partial scan.
                with mock.patch.object(quorum, "_PROJECT_WALK_LIMIT", 0):
                    with self.assertRaisesRegex(RuntimeError, "unscanned"):
                        quorum.build_bwrap_argv(["python3"], home / "out", home / "project", Path(stage))
                # A git checkout git cannot read (e.g. dubious ownership): refuse.
                subprocess.run(["git", "init", "-q", str(home / "project")], check=True)
                with mock.patch.object(quorum, "_git_lines", return_value=None):
                    with self.assertRaisesRegex(RuntimeError, "git cannot inspect"):
                        quorum.build_bwrap_argv(["python3"], home / "out", home / "project", Path(stage))

    def _fake_cli(self, home: Path) -> Path:
        """~/tools/bin/fakecli, a script run by ~/.nvm/v1/bin/fakenode (both under $HOME)."""
        interp = home / ".nvm" / "v1" / "bin" / "fakenode"
        interp.parent.mkdir(parents=True)
        interp.write_text("#!/bin/sh\necho INTERPRETER_OK\n", encoding="utf-8")
        interp.chmod(0o755)
        cli = home / "tools" / "bin" / "fakecli"
        cli.parent.mkdir(parents=True)
        cli.write_text("#!/usr/bin/env fakenode\n", encoding="utf-8")
        cli.chmod(0o755)
        return cli

    def test_bwrap_exposes_home_installed_interpreter(self) -> None:
        import shutil
        import subprocess

        if shutil.which("bwrap") is None:
            self.skipTest("bwrap not installed")
        with tempfile.TemporaryDirectory(dir=self._canary_base()) as tmp, tempfile.TemporaryDirectory() as stage:
            home = self._make_canary_home(Path(tmp))
            cli = self._fake_cli(home)
            path = os.pathsep.join([str(cli.parent), str(home / ".nvm" / "v1" / "bin"), os.environ.get("PATH", "")])
            quorum._BWRAP_CHECKED_PATH = None
            with mock.patch.dict(os.environ, {"HOME": str(home), "PATH": path}):
                argv = quorum.build_bwrap_argv(["fakecli"], home / "out", home / "project", Path(stage))
                env = quorum.contributor_env()
            proc = subprocess.run(argv, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False)
            self.assertEqual(proc.stdout.strip(), "INTERPRETER_OK", proc.stderr)

    def test_bwrap_install_root_never_reexposes_project_masks(self) -> None:
        import shutil

        if shutil.which("bwrap") is None:
            self.skipTest("bwrap not installed")
        with tempfile.TemporaryDirectory(dir=self._canary_base()) as tmp, tempfile.TemporaryDirectory() as stage:
            home = self._make_canary_home(Path(tmp))
            cli = self._fake_cli(home)
            # The reviewed project sits inside the CLI's install dir (~/tools).
            proj = home / "tools" / "proj"
            proj.mkdir()
            (proj / ".env").write_text("CANARY", encoding="utf-8")
            (proj / "main.py").write_text("CANARY", encoding="utf-8")
            (home / "tools" / "notes.txt").write_text("CANARY", encoding="utf-8")
            path = os.pathsep.join([str(cli.parent), str(home / ".nvm" / "v1" / "bin"), os.environ.get("PATH", "")])
            quorum._BWRAP_CHECKED_PATH = None
            paths = [str(proj / ".env"), str(proj / "main.py"), str(home / "tools" / "notes.txt")]
            result = self._run_sandbox_probe(
                ["fakecli"], home, proj, Path(stage), {"PATH": path, "QUORUM_PROBE_PATHS": os.pathsep.join(paths)}
            )
            self.assertEqual(
                result["extra"],
                {str(proj / ".env"): False, str(proj / "main.py"): True, str(home / "tools" / "notes.txt"): False},
            )

    def test_real_runners_read_staged_auth_inside_sandbox(self) -> None:
        """Offline auth checks through the unmodified argv of each installed CLI.

        Skips a runner whose check does not already pass on the host."""
        import shutil
        import subprocess

        if shutil.which("bwrap") is None:
            self.skipTest("bwrap not installed")
        checks = [
            (["codex", "login", "status"], "Logged in"),
            (["claude", "auth", "status"], '"loggedIn": true'),
            (["pi", "--provider", "deepseek", "--list-models", "deepseek"], "deepseek"),
        ]
        quorum._BWRAP_CHECKED_PATH = None
        ran = 0
        for argv, marker in checks:
            if shutil.which(argv[0]) is None:
                continue
            host = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60, check=False)
            if marker not in host.stdout + host.stderr:
                continue
            with self.subTest(runner=argv[0]), tempfile.TemporaryDirectory(dir=quorum._stage_root()) as stage:
                wrapped = quorum.build_bwrap_argv(argv, quorum.REPO_ROOT / "out", quorum.REPO_ROOT, Path(stage))
                proc = subprocess.run(
                    wrapped, env=quorum.contributor_env(), stdin=subprocess.DEVNULL,
                    capture_output=True, text=True, timeout=60, check=False,
                )
                self.assertIn(marker, proc.stdout + proc.stderr)
                ran += 1
        # pi only gets the launched provider's key: other providers' models vanish.
        if shutil.which("pi") is not None and ran:
            host = subprocess.run(["pi", "--list-models", "gemini"], capture_output=True, text=True, timeout=60, check=False)
            if "google" in host.stdout:
                with tempfile.TemporaryDirectory(dir=quorum._stage_root()) as stage:
                    argv = ["pi", "--provider", "deepseek", "--list-models", "gemini"]
                    wrapped = quorum.build_bwrap_argv(argv, quorum.REPO_ROOT / "out", quorum.REPO_ROOT, Path(stage))
                    proc = subprocess.run(
                        wrapped, env=quorum.contributor_env(), stdin=subprocess.DEVNULL,
                        capture_output=True, text=True, timeout=60, check=False,
                    )
                self.assertEqual(proc.returncode, 0, proc.stderr[-300:])
                self.assertIn("No models matching", proc.stdout + proc.stderr)
                self.assertNotIn("google", proc.stdout)
        if ran == 0:
            self.skipTest("no runner CLI logged in on this host")

    def test_bwrap_sandbox_stages_only_runner_credentials(self) -> None:
        import shutil

        if shutil.which("bwrap") is None:
            self.skipTest("bwrap not installed")
        with tempfile.TemporaryDirectory(dir=self._canary_base()) as tmp:
            home = self._make_canary_home(Path(tmp))
            quorum._BWRAP_CHECKED_PATH = None
            with tempfile.TemporaryDirectory() as stage:
                pi = self._run_sandbox_probe(["pi", "--provider", "deepseek"], home, home / "project", Path(stage))
            self.assertEqual(pi["pi_auth_providers"], ["deepseek"])
            self.assertFalse(pi["pi_sessions"])
            self.assertFalse(pi["codex_auth"])
            self.assertFalse(pi["home_env"])

            with tempfile.TemporaryDirectory() as stage:
                codex = self._run_sandbox_probe(["codex", "exec"], home, home / "project", Path(stage))
            self.assertTrue(codex["codex_auth"])
            self.assertFalse(codex["codex_history"])
            self.assertTrue(codex["codex_scratch_writable"])
            self.assertEqual(codex["codex_config"], 'model = "m1"\nservice_tier = "fast"\n')
            self.assertIsNone(codex["pi_auth_providers"])
            self.assertFalse(codex["home_env"])
            # Writes to the staged dir are thrown away; the real agent dir is untouched.
            self.assertFalse((home / ".codex" / "scratch.txt").exists())
            self.assertEqual((home / ".pi/agent/auth.json").read_text(encoding="utf-8").count("CANARY"), 2)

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
