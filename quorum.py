#!/usr/bin/env python3
"""Durable Quorum round-1 runner."""

from __future__ import annotations

import argparse
import atexit
import concurrent.futures
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

import yaml


REPO_ROOT = Path(__file__).resolve().parent
MODEL_REGISTRY_PATH = REPO_ROOT / "models.yaml"
LEDGER_PATH = REPO_ROOT / "calibration" / "ledger.jsonl"
OUTCOME_STATUSES = ("accepted", "partial", "rejected", "later-wrong", "pending")
ASSESSED_PLACEHOLDER = "YYYY-MM-DD"
PROFILE_CONFIG: dict[str, dict[str, object]] = {
    "audit": {
        "topology": "blind",
        "auto_concordance": False,
        "description": "Blind parallel contributors, raw outputs, human synthesis.",
    },
    "panel": {
        "topology": "blind",
        "auto_concordance": True,
        "description": "Blind raw panel with clerical concordance scaffold, no final synthesis.",
    },
}


@dataclass(frozen=True)
class ModelDefinition:
    label: str
    provider: str
    model: str
    command_template: tuple[str, ...]
    cost_tier: str
    tool_policy: str
    fallback_model: str | None = None
    fallback_command_template: tuple[str, ...] | None = None


@dataclass(frozen=True)
class ModelRegistry:
    models: dict[str, ModelDefinition]
    default_contributors: tuple[str, ...]


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def question_hash(question: str) -> str:
    return hashlib.sha256(question.encode("utf-8")).hexdigest()


def make_run_id(question_sha: str) -> str:
    return f"{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}-{question_sha[:8]}"


def relative(path: Path, base: Path) -> str:
    return path.relative_to(base).as_posix()


def model_registry_path() -> Path:
    override = os.environ.get("QUORUM_MODELS_PATH")
    return Path(override) if override else MODEL_REGISTRY_PATH


def ledger_path() -> Path:
    override = os.environ.get("QUORUM_LEDGER_PATH")
    return Path(override) if override else LEDGER_PATH


def read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ValueError(f"file not found: {path}") from exc
    except json.JSONDecodeError as exc:
        raise ValueError(f"failed to parse JSON {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"JSON file must contain an object: {path}")
    return data


def write_json(path: Path, data: dict[str, Any]) -> None:
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def require_string(value: Any, field: str, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"models.{label}.{field} must be a non-empty string")
    return value


def parse_command_template(value: Any, label: str, field: str = "command_template") -> tuple[str, ...]:
    if not isinstance(value, list) or not value:
        raise ValueError(f"models.{label}.{field} must be a non-empty list")
    if not all(isinstance(item, str) for item in value):
        raise ValueError(f"models.{label}.{field} must contain only strings")
    if not any("{prompt}" in item for item in value):
        raise ValueError(f"models.{label}.{field} must contain {{prompt}}")
    return tuple(value)


def load_model_registry(path: Path | None = None) -> ModelRegistry:
    resolved_path = path if path is not None else model_registry_path()
    try:
        data = yaml.safe_load(resolved_path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ValueError(f"model registry not found: {resolved_path}") from exc
    except yaml.YAMLError as exc:
        raise ValueError(f"failed to parse model registry {resolved_path}: {exc}") from exc

    if not isinstance(data, dict):
        raise ValueError("models.yaml must contain a mapping")
    models_data = data.get("models")
    defaults_data = data.get("defaults")
    if not isinstance(models_data, dict) or not models_data:
        raise ValueError("models.yaml must define a non-empty models mapping")
    if not isinstance(defaults_data, dict):
        raise ValueError("models.yaml must define defaults")

    models: dict[str, ModelDefinition] = {}
    for label, entry in models_data.items():
        if not isinstance(label, str) or not label:
            raise ValueError("model labels must be non-empty strings")
        if not isinstance(entry, dict):
            raise ValueError(f"models.{label} must be a mapping")
        raw_fb_model = entry.get("fallback_model")
        raw_fb_cmd = entry.get("fallback_command_template")
        if (raw_fb_model is None) != (raw_fb_cmd is None):
            raise ValueError(
                f"models.{label} must define both fallback_model and fallback_command_template or neither"
            )
        fb_model = require_string(raw_fb_model, "fallback_model", label) if raw_fb_model is not None else None
        fb_cmd = (
            parse_command_template(raw_fb_cmd, label, "fallback_command_template")
            if raw_fb_cmd is not None
            else None
        )
        models[label] = ModelDefinition(
            label=label,
            provider=require_string(entry.get("provider"), "provider", label),
            model=require_string(entry.get("model"), "model", label),
            command_template=parse_command_template(entry.get("command_template"), label),
            cost_tier=require_string(entry.get("cost_tier"), "cost_tier", label),
            tool_policy=require_string(entry.get("tool_policy"), "tool_policy", label),
            fallback_model=fb_model,
            fallback_command_template=fb_cmd,
        )

    default_contributors = defaults_data.get("contributors")
    if not isinstance(default_contributors, list) or not default_contributors:
        raise ValueError("defaults.contributors must be a non-empty list")
    if not all(isinstance(label, str) for label in default_contributors):
        raise ValueError("defaults.contributors must contain only strings")
    default_labels = tuple(default_contributors)
    validate_model_selection(default_labels, models)
    return ModelRegistry(models=models, default_contributors=default_labels)


def parse_model_labels(model_arg: str | None, registry: ModelRegistry) -> tuple[str, ...]:
    if model_arg is None:
        return registry.default_contributors
    labels = tuple(label.strip() for label in model_arg.split(","))
    if not labels or any(not label for label in labels):
        raise ValueError("--models must be a comma-separated list of model labels")
    validate_model_selection(labels, registry.models)
    return labels


def validate_model_selection(labels: Sequence[str], models: dict[str, ModelDefinition]) -> None:
    seen: set[str] = set()
    duplicates: list[str] = []
    unknown: list[str] = []
    for label in labels:
        if label in seen and label not in duplicates:
            duplicates.append(label)
        seen.add(label)
        if label not in models and label not in unknown:
            unknown.append(label)
    if unknown:
        raise ValueError(f"unknown model label(s): {', '.join(unknown)}")
    if duplicates:
        raise ValueError(f"duplicate model label(s): {', '.join(duplicates)}")


def write_templates(run_dir: Path, selected_labels: Sequence[str]) -> None:
    (run_dir / "question-audit.md").write_text(
        """# Question Audit

Status: not recorded

## Checklist

- [ ] Carrier terms checked against authoritative project sources.
- [ ] Implicit assumptions checked against authoritative sources.
- [ ] Prompt allows reframing and challenges implicit assumptions.
- [ ] Imprecise technical terms checked against documentation.
- [ ] Upstream conclusions and adjacent constraints labeled by epistemic status.
- [ ] Double-interpretation phrasing split into precise propositions.

## Notes

Not recorded.
""",
        encoding="utf-8",
    )
    contributor_notes = "\n".join(f"- {label}:" for label in selected_labels)
    (run_dir / "outcome.md").write_text(
        f"""# Outcome

Status: accepted | partial | rejected | later-wrong | pending
Assessed: YYYY-MM-DD
Key Contributor: none

## What Was Useful

Pending.

## What Was Wrong Or Misleading

Pending.

## Key Insight

Pending.

## Contributor Notes

{contributor_notes}

## Follow-Up

Pending.
""",
        encoding="utf-8",
    )


def substitute_prompt(argv: Sequence[str], prompt: str) -> list[str]:
    quorum_root = str(REPO_ROOT)
    return [item.replace("{quorum_root}", quorum_root).replace("{prompt}", prompt) for item in argv]


def command_for(model: ModelDefinition, prompt: str) -> tuple[list[str], list[str]]:
    test_override = os.environ.get(f"QUORUM_TEST_CMD_{model.label}")
    if test_override:
        argv = shlex.split(test_override)
        return argv, argv

    model_override = os.environ.get(f"QUORUM_MODEL_CMD_{model.label}")
    if model_override:
        template = shlex.split(model_override)
        if any("{prompt}" in item for item in template):
            return substitute_prompt(template, prompt), template
        return [*substitute_prompt(template, prompt), prompt], [*template, "{prompt}"]

    return substitute_prompt(model.command_template, prompt), list(model.command_template)


def fallback_command_for(model: ModelDefinition, prompt: str) -> tuple[list[str], list[str]] | None:
    test_fb_override = os.environ.get(f"QUORUM_TEST_FALLBACK_CMD_{model.label}")
    if test_fb_override:
        argv = shlex.split(test_fb_override)
        return argv, argv

    if os.environ.get(f"QUORUM_TEST_CMD_{model.label}") or os.environ.get(f"QUORUM_MODEL_CMD_{model.label}"):
        return None

    if model.fallback_command_template is None:
        return None

    return substitute_prompt(model.fallback_command_template, prompt), list(model.fallback_command_template)


def should_isolate_cwd(model: ModelDefinition, run_dir: Path) -> bool:
    if model.tool_policy == "no_tools":
        return True
    try:
        cwd = Path.cwd().resolve()
    except OSError:
        return True
    resolved_run_dir = run_dir.resolve()
    if cwd == resolved_run_dir or resolved_run_dir in cwd.parents:
        return True
    # Reviewing $HOME, /, /run, /tmp, ... would hand contributors whatever the
    # sandbox hides: run them in an empty dir instead.
    return _is_broad_review_root(cwd)


# Contributors get an allowlisted environment: the parent's env may carry tokens
# (SSH agent socket, messaging tokens, provider keys) that a prompt-injected
# contributor could read via /proc/self/environ and send to its provider.
# Provider auth comes from the per-run agent dir instead (see _stage_agent_dir).
# Extra names can be passed with QUORUM_SANDBOX_ENV_PASS=NAME1,NAME2.
_CONTRIBUTOR_ENV_ALLOWLIST = frozenset(
    {
        "PATH",
        "HOME",
        "USER",
        "LOGNAME",
        "SHELL",
        "LANG",
        "LANGUAGE",
        "TERM",
        "TZ",
        "NO_COLOR",
        "COLORTERM",
        "TMPDIR",
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
        "XDG_CACHE_HOME",
        "XDG_STATE_HOME",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "NO_PROXY",
        "http_proxy",
        "https_proxy",
        "no_proxy",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
        "NODE_EXTRA_CA_CERTS",
    }
)


def contributor_env() -> dict[str, str]:
    extra = {name.strip() for name in os.environ.get("QUORUM_SANDBOX_ENV_PASS", "").split(",") if name.strip()}
    env = {
        key: value
        for key, value in os.environ.items()
        if key in _CONTRIBUTOR_ENV_ALLOWLIST or key.startswith("LC_") or key in extra
    }
    # A proxy URL can embed user:password@; keep only credential-free ones.
    for key in [k for k in env if k.lower().endswith("_proxy") and k.lower() != "no_proxy"]:
        if "@" in env[key] and key not in extra:
            del env[key]
    env["GIT_OPTIONAL_LOCKS"] = "0"
    env["GIT_PAGER"] = "cat"
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_CONFIG_COUNT"] = "2"
    env["GIT_CONFIG_KEY_0"] = "core.fsmonitor"
    env["GIT_CONFIG_VALUE_0"] = "false"
    env["GIT_CONFIG_KEY_1"] = "core.hooksPath"
    env["GIT_CONFIG_VALUE_1"] = "/dev/null"
    env["PAGER"] = "cat"
    return env


def _is_under(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


_BWRAP_LOCK = threading.Lock()
_BWRAP_CHECKED_PATH: str | None = None


def _bwrap_install_command() -> list[str] | None:
    pkg_managers: tuple[tuple[str, list[str]], ...] = (
        ("apt-get", ["apt-get", "install", "-y", "bubblewrap"]),
        ("dnf", ["dnf", "install", "-y", "bubblewrap"]),
        ("pacman", ["pacman", "-S", "--noconfirm", "bubblewrap"]),
        ("apk", ["apk", "add", "bubblewrap"]),
        ("zypper", ["zypper", "--non-interactive", "install", "bubblewrap"]),
    )
    pkg_cmd: list[str] | None = None
    for binary, cmd in pkg_managers:
        if shutil.which(binary) is not None:
            pkg_cmd = cmd
            break
    if pkg_cmd is None:
        return None

    if hasattr(os, "geteuid") and os.geteuid() == 0:
        return pkg_cmd

    agent_sudo = shutil.which("agent-sudo")
    if agent_sudo is None:
        local_agent_sudo = Path.home() / ".local" / "bin" / "agent-sudo"
        if local_agent_sudo.is_file():
            agent_sudo = str(local_agent_sudo)
    if agent_sudo is not None:
        return [
            agent_sudo,
            "-r",
            "Install bubblewrap (bwrap) for Quorum read-only contributor sandboxing",
            *pkg_cmd,
        ]

    if shutil.which("sudo") is not None:
        return ["sudo", *pkg_cmd]

    if shutil.which("pkexec") is not None:
        return ["pkexec", *pkg_cmd]

    return None


def ensure_bwrap() -> str | None:
    global _BWRAP_CHECKED_PATH
    if os.environ.get("QUORUM_DISABLE_BWRAP") == "1":
        return None

    with _BWRAP_LOCK:
        if _BWRAP_CHECKED_PATH and Path(_BWRAP_CHECKED_PATH).exists():
            return _BWRAP_CHECKED_PATH

        found = shutil.which("bwrap")
        if found is not None:
            _BWRAP_CHECKED_PATH = found
            return found

        # Opt-in only: quorum is also launched by unattended agents (nanobot), and a
        # sandbox helper that escalates to root as a side effect is a surprise. By
        # default a missing bwrap fails closed with an install hint.
        if sys.platform == "linux" and os.environ.get("QUORUM_AUTO_INSTALL_BWRAP", "0") == "1":
            install_cmd = _bwrap_install_command()
            if install_cmd is not None:
                print(
                    f"bwrap not found; attempting automatic installation via: {' '.join(install_cmd)}",
                    file=sys.stderr,
                )
                subprocess.run(install_cmd, check=False)
                found = shutil.which("bwrap")
                if found is not None:
                    _BWRAP_CHECKED_PATH = found
                    return found

        raise RuntimeError(
            "bwrap (bubblewrap) is required for read-only contributor isolation and was not found. "
            "Install package 'bubblewrap' (or set QUORUM_AUTO_INSTALL_BWRAP=1 to let quorum try), "
            "or set QUORUM_DISABLE_BWRAP=1 to run contributors unsandboxed."
        )


# Paths under $HOME that hold credentials, private data or agent state. $HOME is
# already hidden inside the sandbox; these masks also apply when the reviewed repo
# (cwd) is $HOME itself or contains them. Agent dirs are masked here and then
# replaced by the runner's per-run staged dir (see _stage_agent_dir).
_HOME_SECRET_PATHS = (
    ".env",
    ".ssh",
    ".gnupg",
    ".netrc",
    ".git-credentials",
    ".npmrc",
    ".pypirc",
    ".aws",
    ".azure",
    ".kube",
    ".docker",
    ".password-store",
    ".mozilla",
    ".nanobot",
    ".claude",
    ".claude.json",
    ".codex",
    ".pi",
    ".gemini",
    ".config/gcloud",
    ".config/gh",
    ".config/rclone",
    ".config/Claude",
    ".config/google-chrome",
    ".config/chromium",
    ".local/share/keyrings",
    ".local/share/agent-memory",
)

# Per runner: agent dir relative to $HOME, and credential files bound read-write
# from the real agent dir (OAuth CLIs refresh tokens in place; a copy would lose a
# rotated refresh token and log the user out). Everything else the CLI writes
# (sessions, logs, caches) lands in a throwaway staged dir.
_RUNNER_AGENT_DIRS: dict[str, tuple[str, tuple[str, ...]]] = {
    "pi": (".pi/agent", ()),
    "codex": (".codex", ("auth.json",)),
    "claude": (".claude", (".credentials.json",)),
}


def _argv_option(argv: Sequence[str], name: str) -> str | None:
    for idx, token in enumerate(argv):
        if token == name and idx + 1 < len(argv):
            return argv[idx + 1]
        if token.startswith(name + "="):
            return token.split("=", 1)[1]
    return None


def _write_private_json(path: Path, data: object) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(data, handle)


def _stage_agent_dir(
    runner_name: str, argv: Sequence[str], real_dir: Path, stage_dir: Path, dest_dir: Path
) -> list[str]:
    """Fill stage_dir with the minimum the runner needs; return extra bwrap binds.

    real_dir is the resolved host agent dir, dest_dir the path the CLI opens
    (they differ when e.g. ~/.codex is a symlink)."""
    _rel, rw_files = _RUNNER_AGENT_DIRS[runner_name]
    binds: list[str] = []
    if runner_name == "pi":
        # pi keeps every provider's key in one auth.json: give the contributor only
        # the entry for the provider it was launched with.
        provider = _argv_option(argv, "--provider")
        for name in ("auth.json", "models.json"):
            source = real_dir / name
            if provider is None or not source.is_file():
                continue
            try:
                data = json.loads(source.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if name == "auth.json" and isinstance(data, dict):
                filtered: object = {provider: data[provider]} if provider in data else {}
            elif name == "models.json" and isinstance(data, dict):
                providers = data.get("providers", {})
                filtered = {"providers": {provider: providers[provider]} if provider in providers else {}}
            else:
                continue
            _write_private_json(stage_dir / name, filtered)
    elif runner_name == "codex":
        # Keep top-level settings (model, reasoning effort, service tier, ...) but
        # drop every table: MCP servers, plugins, hooks, memories, project trust.
        source = real_dir / "config.toml"
        if source.is_file():
            kept: list[str] = []
            try:
                lines = source.read_text(encoding="utf-8").splitlines()
            except OSError:
                lines = []
            for line in lines:
                if line.lstrip().startswith("["):
                    break
                if re.match(r"^[A-Za-z0-9_-]+\s*=\s*(\"[^\"\n]*\"|'[^'\n]*'|[A-Za-z0-9_.+-]+)\s*(#.*)?$", line):
                    kept.append(line)
            fd = os.open(stage_dir / "config.toml", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write("\n".join(kept) + ("\n" if kept else ""))
    for name in rw_files:
        source = real_dir / name
        if source.is_file():
            (stage_dir / name).touch(mode=0o600)
            binds.extend(["--bind", str(source.resolve()), str(dest_dir / name)])
    return binds


def _runner_install_root(executable: Path, home: Path) -> Path | None:
    """Directory holding the runner's code, for re-exposing it under a hidden $HOME."""
    if not _is_under(executable, home):
        return None
    for ancestor in executable.parents:
        if ancestor == home or not _is_under(ancestor, home):
            break
        if (ancestor / "package.json").is_file():
            return ancestor
    parent = executable.parent
    return parent.parent if parent.name == "bin" else parent


_STAGE_ROOT: Path | None = None


def _stage_root() -> Path:
    """Private parent for all per-contributor stage dirs, masked in every sandbox.

    Contributors share one UID, so file modes do not keep one contributor's
    staged credentials from another; the mask does. It lives in the per-user
    runtime dir (tmpfs, cleared at logout) when there is one, so a staged key
    left behind by a crash does not persist on disk."""
    global _STAGE_ROOT
    with _BWRAP_LOCK:
        if _STAGE_ROOT is None or not _STAGE_ROOT.is_dir():
            runtime_dir = os.environ.get("XDG_RUNTIME_DIR")
            parent = runtime_dir if runtime_dir and os.access(runtime_dir, os.W_OK) else None
            _STAGE_ROOT = Path(tempfile.mkdtemp(prefix="quorum-stages-", dir=parent)).resolve()
            atexit.register(shutil.rmtree, _STAGE_ROOT, True)
        return _STAGE_ROOT


# Hidden wholesale in every sandbox, besides /tmp and the home dirs: host service
# sockets (Docker, snapd, D-Bus, systemd) live in /run, and a contributor with a
# shell could drive them.
_SYSTEM_HIDDEN_ROOTS = ("/media", "/mnt", "/run", "/var/tmp", "/var/snap", "/srv")


def _hidden_roots() -> list[Path]:
    home = Path.home().resolve()
    roots = [home.parent if home.parent != Path("/") else home]
    roots += [Path(path) for path in _SYSTEM_HIDDEN_ROOTS]
    runtime_dir = os.environ.get("XDG_RUNTIME_DIR")
    if runtime_dir:
        roots.append(Path(runtime_dir))
    return [hidden.resolve() for hidden in roots if hidden.is_dir()]


def _is_broad_review_root(path: Path) -> bool:
    """True when mounting path would undo a hidden root: /, $HOME, /home, /run,
    /tmp, ... or any ancestor of one. Contributors then get an empty cwd."""
    path = path.resolve()
    if path == Path("/"):
        return True
    guarded = [*_hidden_roots(), Path("/tmp").resolve(), Path.home().resolve()]
    return any(_is_under(hidden, path) for hidden in guarded)


def _git_dirs(cwd: Path) -> tuple[Path, Path] | None:
    """(git dir, common dir) of the checkout containing cwd, or None outside git.

    In a linked worktree both live outside the worktree itself."""
    lines = _git_lines(cwd, "rev-parse", "--path-format=absolute", "--absolute-git-dir", "--git-common-dir", sep="\n")
    if lines is None or len(lines) < 2:
        return None
    git_dir, common_dir = Path(lines[0]).resolve(), Path(lines[1]).resolve()
    if not git_dir.is_dir() or not common_dir.is_dir():
        return None
    return git_dir, common_dir


def _inside_git_marker(cwd: Path) -> bool:
    return any((ancestor / ".git").exists() for ancestor in (cwd, *cwd.parents))


# Secret-looking files inside a reviewed project, masked whether tracked or not
# (a committed .env template filled in locally holds live keys), plus every
# git-ignored entry.
_PROJECT_SECRET_NAMES = frozenset(
    {
        ".env",
        ".envrc",
        ".netrc",
        ".npmrc",
        ".pypirc",
        ".git-credentials",
        "id_rsa",
        "id_ecdsa",
        "id_ed25519",
        "credentials.json",
        "secrets.json",
        "secrets.yaml",
        "secrets.yml",
        "service-account.json",
    }
)
_PROJECT_SECRET_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".kdbx", ".tfstate")
_ENV_TEMPLATE_SUFFIXES = (".example", ".sample", ".template", ".dist", ".defaults")
_PROJECT_WALK_SKIP = frozenset({".git", "node_modules", ".venv", "venv", "__pycache__"})
_PROJECT_WALK_LIMIT = 200_000


def _is_secret_name(name: str) -> bool:
    if name in _PROJECT_SECRET_NAMES or name.endswith(_PROJECT_SECRET_SUFFIXES):
        return True
    return name.startswith(".env.") and not name.endswith(_ENV_TEMPLATE_SUFFIXES)


def _git_lines(cwd: Path, *args: str, sep: str = "\0") -> list[str] | None:
    try:
        completed = subprocess.run(
            ["git", "-C", str(cwd), *args],
            env=contributor_env(),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    return [entry for entry in completed.stdout.split(sep) if entry]


def _project_secret_paths(project: Path, in_git: bool) -> list[Path]:
    """Paths inside a reviewed project to mask: git-ignored entries, then a
    name-based walk of the rest (tracked and untracked files, nested repos and
    submodules). Fails closed when it cannot enumerate the project."""
    masks: list[Path] = []
    ignored_dirs: set[Path] = set()
    if in_git:
        ignored = _git_lines(project, "ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--directory")
        if ignored is None:
            raise RuntimeError(f"cannot list git-ignored files in {project}; refusing to expose it to contributors")
        for rel in ignored:
            path = project / rel.rstrip("/")
            masks.append(path)
            if rel.endswith("/"):
                ignored_dirs.add(path)
    seen = 0
    for dirpath, dirnames, filenames in os.walk(project):
        base = Path(dirpath)
        dirnames[:] = [d for d in dirnames if d not in _PROJECT_WALK_SKIP and base / d not in ignored_dirs]
        seen += len(filenames)
        if seen > _PROJECT_WALK_LIMIT:
            raise RuntimeError(
                f"{project} holds more than {_PROJECT_WALK_LIMIT} files; refusing to expose it unscanned "
                "(run quorum from the project directory)"
            )
        masks.extend(base / name for name in filenames if _is_secret_name(name))
    return masks


_URL_CREDENTIALS = re.compile(r"(://)[^/\s@]+@")
_GIT_SECRET_KEY = re.compile(r"^\s*(extraheader|password|token)\s*=", re.IGNORECASE)


def _sanitized_git_configs(git_dirs: tuple[Path, Path] | None, stage_dir: Path | None) -> list[str]:
    """Bind scrubbed copies over every git config contributors can see: URL
    userinfo stripped, http.extraHeader/password/token lines dropped. Covers the
    worktree config and submodule configs; unreadable configs are blanked."""
    if git_dirs is None or stage_dir is None:
        return []
    git_dir, common_dir = git_dirs
    candidates = [git_dir / "config", git_dir / "config.worktree", common_dir / "config", common_dir / "config.worktree"]
    modules = common_dir / "modules"
    if modules.is_dir():
        candidates += sorted(modules.glob("**/config"))
    binds: list[str] = []
    for idx, path in enumerate(dict.fromkeys(candidates)):
        if not path.is_file():
            continue
        try:
            text = path.read_bytes().decode("latin-1")
        except OSError:
            binds.extend(["--ro-bind", "/dev/null", str(path)])
            continue
        lines = _URL_CREDENTIALS.sub(r"\1", text).split("\n")
        clean = "\n".join(line for line in lines if not _GIT_SECRET_KEY.match(line))
        copy = stage_dir / f".quorum-gitconfig-{idx}"
        fd = os.open(copy, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(clean.encode("latin-1"))
        binds.extend(["--ro-bind", str(copy), str(path)])
    return binds


def _shebang_interpreter(executable: Path) -> Path | None:
    """Interpreter of a script runner (`#!/usr/bin/env node` -> node on PATH)."""
    try:
        with executable.open("rb") as handle:
            first = handle.readline(256)
    except OSError:
        return None
    if not first.startswith(b"#!"):
        return None
    parts = first[2:].decode("utf-8", "replace").split()
    if not parts:
        return None
    program = parts[0]
    if Path(program).name == "env":
        names = [part for part in parts[1:] if not part.startswith("-")]
        if not names:
            return None
        found = shutil.which(names[0])
        return Path(found).absolute() if found else None
    return Path(program)


def build_bwrap_argv(
    argv: Sequence[str], run_dir: Path, target_cwd: Path, stage_dir: Path | None = None
) -> list[str]:
    """Wrap a contributor command in bwrap.

    Layout, in mount order (later mounts win):
      1. read-only /, fresh /dev, /proc and /tmp;
      2. hide every home dir, /run, /var/tmp, /var/snap, /srv, /media, /mnt and
         the user's runtime dir; bring back the DNS stub;
      3. re-expose read-only the reviewed project (cwd) and its git dirs when it
         is a linked worktree, plus quorum's git-readonly.ts pi extension;
      4. mask home secret paths, agent state, run_dir/history/calibration, the
         stage root, the project's git-ignored entries and secret-named files;
         bind scrubbed copies over its git configs;
      5. mount the runner's staged agent dir (read-write, discarded after the run)
         plus its own credential file;
      6. re-expose read-only the runner's install dir and script interpreter,
         never a dir that covers anything exposed or masked above.
    The network stays shared: contributors must reach their provider API. That
    also leaves abstract Unix sockets (e.g. X11's @/tmp/.X11-unix/X0) reachable.
    """
    bwrap_bin = ensure_bwrap()
    if bwrap_bin is None:
        return list(argv)

    resolved_cwd = target_cwd.resolve()
    resolved_repo = REPO_ROOT.resolve()
    resolved_run_dir = run_dir.resolve()
    tmp_root = Path("/tmp").resolve()
    home = Path.home().resolve()
    runner_name = Path(argv[0]).name if argv else ""

    bwrap_cmd: list[str] = [
        bwrap_bin,
        "--unshare-pid",
        "--unshare-ipc",
        "--unshare-uts",
        "--die-with-parent",
        "--ro-bind",
        "/",
        "/",
        "--dev",
        "/dev",
        "--proc",
        "/proc",
        "--tmpfs",
        str(tmp_root),
    ]

    # 2. Hide homes (all of /home when $HOME lives there), extra mounts, sockets.
    hidden_roots = _hidden_roots()
    for hidden in hidden_roots:
        bwrap_cmd.extend(["--tmpfs", str(hidden)])
    # /etc/resolv.conf usually points into /run (systemd-resolved stub).
    resolv = Path("/etc/resolv.conf").resolve()
    if resolv.is_file() and any(_is_under(resolv, hidden) for hidden in hidden_roots):
        bwrap_cmd.extend(["--ro-bind", str(resolv), str(resolv)])

    # 3. Re-expose what contributors are meant to read. A broad root (/, $HOME,
    # /run, /tmp, ...) is never mounted: should_isolate_cwd gives an empty cwd.
    exposed: list[Path] = []
    git_dirs = None
    if not _is_broad_review_root(resolved_cwd):
        git_dirs = _git_dirs(resolved_cwd)
        if git_dirs is None and _inside_git_marker(resolved_cwd):
            raise RuntimeError(f"git cannot inspect {resolved_cwd}; refusing to expose it to contributors")
        review_paths = [resolved_cwd, *(git_dirs or ())]
        for path in review_paths:
            if _is_broad_review_root(path) or any(_is_under(path, seen) for seen in exposed):
                continue
            bwrap_cmd.extend(["--ro-bind", str(path), str(path)])
            exposed.append(path)
    extension = resolved_repo / "git-readonly.ts"
    if extension.is_file() and not any(_is_under(extension, seen) for seen in exposed):
        bwrap_cmd.extend(["--ro-bind", str(extension), str(extension)])

    # 4. Masks. Only needed where something visible could still contain them.
    def visible(path: Path) -> bool:
        if any(_is_under(path, seen) for seen in exposed):
            return True
        if _is_under(path, tmp_root):
            return False
        return not any(_is_under(path, hidden) for hidden in hidden_roots)

    mask_candidates = [home / rel for rel in _HOME_SECRET_PATHS]
    mask_candidates += [resolved_repo / "history", resolved_repo / "calibration", resolved_run_dir]
    if stage_dir is not None:
        mask_candidates.append(stage_dir.resolve().parent)
    if resolved_cwd in exposed:
        mask_candidates += _project_secret_paths(resolved_cwd, git_dirs is not None)
    seen_masks: set[Path] = set()
    for candidate in mask_candidates:
        if not candidate.exists():
            continue
        masked = candidate.resolve()
        if masked in seen_masks or not visible(masked):
            continue
        seen_masks.add(masked)
        if masked.is_dir():
            bwrap_cmd.extend(["--tmpfs", str(masked)])
        else:
            bwrap_cmd.extend(["--ro-bind", "/dev/null", str(masked)])

    if exposed:
        bwrap_cmd.extend(_sanitized_git_configs(git_dirs, stage_dir))

    # 5. Runner's own agent dir: staged copy holding only what this call needs.
    agent_entry = _RUNNER_AGENT_DIRS.get(runner_name)
    agent_path = home / agent_entry[0] if agent_entry is not None else None
    if agent_entry is not None and agent_path is not None and stage_dir is not None and agent_path.is_dir():
        extra_binds = _stage_agent_dir(runner_name, argv, agent_path.resolve(), stage_dir, agent_path)
        bwrap_cmd.extend(["--bind", str(stage_dir), str(agent_path)])
        bwrap_cmd.extend(extra_binds)

    # 6. Runner install dir (e.g. ~/.npm-global/.../pi-coding-agent), its PATH
    # entry, and its script interpreter (e.g. node under ~/.nvm). An install dir
    # that would cover anything exposed or masked above is narrowed to the file.
    inner_argv = list(argv)
    guarded = [*exposed, *seen_masks, home, *(home / rel for rel in _HOME_SECRET_PATHS)]
    if agent_path is not None:
        guarded.append(agent_path)
    programs: list[Path] = []
    which_path = shutil.which(argv[0]) if argv else None
    if which_path is not None:
        programs.append(Path(which_path).absolute())
        interpreter = _shebang_interpreter(programs[0].resolve())
        if interpreter is not None:
            programs.append(interpreter)
    for idx, launcher in enumerate(programs):
        executable = launcher.resolve()
        install_root = _runner_install_root(executable, home)
        if install_root is None:
            continue
        if any(_is_under(path, install_root) for path in guarded):
            install_root = executable
        bwrap_cmd.extend(["--ro-bind", str(install_root), str(install_root)])
        if launcher != executable and _is_under(launcher, home):
            if any(_is_under(launcher, seen) for seen in exposed):
                # The launcher's symlink chain may run through a masked agent dir
                # (~/.local/bin/codex -> ~/.codex/packages/...): exec the target.
                if idx == 0:
                    inner_argv[0] = str(executable)
            else:
                bwrap_cmd.extend(["--symlink", str(executable), str(launcher)])

    if runner_name == "codex":
        # codex's own read-only sandbox cannot start inside bwrap on Ubuntu 24.04+:
        # AppArmor's bwrap-userns-restrict profile moves bwrap's children into
        # unpriv_bwrap, which denies nested user namespaces, and codex's legacy
        # landlock mode now also requires bubblewrap. So codex runs with its sandbox
        # off and the outer bwrap (read-only fs, secrets masked, throwaway
        # agent dir) is the boundary. Its shell tool keeps network access, so the
        # only secret it can reach is its own OpenAI token.
        transformed: list[str] = []
        idx = 0
        while idx < len(inner_argv):
            token = inner_argv[idx]
            if token in {"-s", "--sandbox"} and idx + 1 < len(inner_argv) and inner_argv[idx + 1] == "read-only":
                transformed.extend(["-s", "danger-full-access"])
                idx += 2
            elif token in {"-s=read-only", "--sandbox=read-only"}:
                transformed.extend(["-s", "danger-full-access"])
                idx += 1
            else:
                transformed.append(token)
                idx += 1
        inner_argv = transformed

    bwrap_cmd.extend(["--chdir", str(resolved_cwd)])
    bwrap_cmd.append("--")
    bwrap_cmd.extend(inner_argv)
    return bwrap_cmd


def _execute_argv(argv: Sequence[str], model: ModelDefinition, run_dir: Path, target_output: Path) -> int:
    exit_code = 127
    try:
        if not argv:
            raise OSError("empty command")
        if shutil.which(argv[0]) is None and not Path(argv[0]).exists():
            raise FileNotFoundError(2, "command not found", argv[0])
        env = contributor_env()
        with (
            target_output.open("w", encoding="utf-8") as output_file,
            tempfile.TemporaryDirectory(prefix=f"{model.label}-", dir=_stage_root()) as stage_dir,
        ):
            if should_isolate_cwd(model, run_dir):
                with tempfile.TemporaryDirectory(prefix=f"quorum-{model.label}-") as isolated_cwd:
                    isolated_path = Path(isolated_cwd)
                    effective_argv = build_bwrap_argv(argv, run_dir, isolated_path, Path(stage_dir))
                    completed = subprocess.run(
                        effective_argv,
                        cwd=isolated_cwd,
                        env=env,
                        stdin=subprocess.DEVNULL,
                        stdout=output_file,
                        stderr=subprocess.STDOUT,
                        text=True,
                        check=False,
                    )
            else:
                cwd_path = Path.cwd().resolve()
                effective_argv = build_bwrap_argv(argv, run_dir, cwd_path, Path(stage_dir))
                completed = subprocess.run(
                    effective_argv,
                    cwd=str(cwd_path),
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=output_file,
                    stderr=subprocess.STDOUT,
                    text=True,
                    check=False,
                )
        exit_code = completed.returncode
    except FileNotFoundError as exc:
        target_output.write_text(f"ERROR: command not found: {exc.filename}\n", encoding="utf-8")
    except (OSError, RuntimeError) as exc:
        target_output.write_text(f"ERROR: failed to run {' '.join(argv)}: {exc}\n", encoding="utf-8")
        exit_code = 126
    return exit_code


def _is_quota_or_failed_output(exit_code: int, output_path: Path) -> bool:
    if exit_code != 0:
        return True
    try:
        text = output_path.read_text(encoding="utf-8", errors="replace").lstrip()
    except OSError:
        return True
    if not text:
        return True
    return text.startswith('{"error":')


def run_contributor(
    model: ModelDefinition,
    prompt: str,
    run_dir: Path,
    output_path: Path | None = None,
    status_path: Path | None = None,
) -> dict[str, object]:
    resolved_output = output_path if output_path is not None else run_dir / "raw" / f"{model.label}.txt"
    resolved_status = status_path if status_path is not None else run_dir / "statuses" / f"{model.label}.status"
    argv, redacted_argv = command_for(model, prompt)

    started = time.monotonic()
    exit_code = _execute_argv(argv, model, run_dir, resolved_output)

    effective_model = model.model
    effective_redacted_argv = redacted_argv
    fallback_used = False
    primary_exit_code: int | None = None
    primary_failed_rel: str | None = None

    fb_pair = fallback_command_for(model, prompt)
    if fb_pair is not None and model.fallback_model and _is_quota_or_failed_output(exit_code, resolved_output):
        primary_exit_code = exit_code
        primary_failed_path = resolved_output.with_name(f"{model.label}.primary_failed.txt")
        shutil.copyfile(resolved_output, primary_failed_path)
        primary_failed_rel = relative(primary_failed_path, run_dir)

        fb_argv, fb_redacted_argv = fb_pair
        exit_code = _execute_argv(fb_argv, model, run_dir, resolved_output)
        effective_model = model.fallback_model
        effective_redacted_argv = fb_redacted_argv
        fallback_used = True

    elapsed = time.monotonic() - started
    if fallback_used:
        status_line = (
            f"{model.label} done: rc={exit_code} elapsed={elapsed:.3f}s "
            f"(fallback={effective_model} primary_model={model.model} primary_rc={primary_exit_code})\n"
        )
    else:
        status_line = f"{model.label} done: rc={exit_code} elapsed={elapsed:.3f}s\n"
    resolved_status.write_text(status_line, encoding="utf-8")

    result: dict[str, object] = {
        "label": model.label,
        "provider": model.provider,
        "requested_model": model.model,
        "model": effective_model,
        "fallback_used": fallback_used,
        "fallback_model": model.fallback_model,
        "cost_tier": model.cost_tier,
        "tool_policy": model.tool_policy,
        "command_template": effective_redacted_argv,
        "command": effective_redacted_argv,
        "output": relative(resolved_output, run_dir),
        "status": relative(resolved_status, run_dir),
        "output_path": relative(resolved_output, run_dir),
        "status_path": relative(resolved_status, run_dir),
        "exit_code": exit_code,
        "elapsed_seconds": round(elapsed, 3),
    }
    if fallback_used:
        result["primary_exit_code"] = primary_exit_code
        result["primary_output"] = primary_failed_rel
    return result


def build_manifest(
    run_id: str,
    created_at: str,
    q_hash: str,
    run_dir: Path,
    results: Sequence[dict[str, object]],
    profile: str,
) -> dict[str, object]:
    contributors = {str(result["label"]): result for result in results}
    labels = [str(result["label"]) for result in results]
    profile_settings = PROFILE_CONFIG[profile]
    return {
        "run_id": run_id,
        "created_at": created_at,
        "question_hash": f"sha256:{q_hash}",
        "profile": profile,
        "profile_settings": profile_settings,
        "topology": str(profile_settings["topology"]),
        "question_file": "question.txt",
        "question_audit_file": "question-audit.md",
        "artifacts": {
            "question": "question.txt",
            "question_audit": "question-audit.md",
            "synthesis": "synthesis.md",
            "concordance": "concordance.json",
            "outcome": "outcome.md",
            "run_manifest": "run.json",
            "raw": {label: f"raw/{label}.txt" for label in labels},
            "statuses": {label: f"statuses/{label}.status" for label in labels},
        },
        "models": list(results),
        "contributors": contributors,
    }


def parse_prefixed_field(lines: Sequence[str], prefix: str) -> str:
    for line in lines:
        if line.startswith(prefix):
            return line[len(prefix) :].strip()
    raise ValueError(f"outcome.md is missing {prefix.rstrip(':')}")


def parse_optional_prefixed_field(lines: Sequence[str], prefix: str, default: str) -> str:
    for line in lines:
        if line.startswith(prefix):
            return line[len(prefix) :].strip()
    return default


def parse_markdown_sections(text: str) -> tuple[list[str], dict[str, str]]:
    header: list[str] = []
    sections: dict[str, list[str]] = {}
    current: str | None = None
    for line in text.splitlines():
        if line.startswith("## "):
            current = line[3:].strip()
            sections[current] = []
            continue
        if current is None:
            header.append(line)
        else:
            sections[current].append(line)
    return header, {name: "\n".join(lines).strip() for name, lines in sections.items()}


def require_completed_section(sections: dict[str, str], name: str) -> str:
    value = sections.get(name, "").strip()
    if not value or value == "Pending.":
        raise ValueError(f"outcome.md section is incomplete: {name}")
    return value


def parse_contributor_notes(text: str, labels: Sequence[str]) -> dict[str, str]:
    notes: dict[str, list[str]] = {}
    current_label: str | None = None
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("- "):
            item = stripped[2:]
            if ":" not in item:
                raise ValueError("contributor notes must use '- label: note' lines")
            label, note = item.split(":", 1)
            label = label.strip()
            if label not in labels:
                raise ValueError(f"contributor note references unknown model label: {label}")
            current_label = label
            notes.setdefault(label, [])
            note = note.strip()
            if note:
                notes[label].append(note)
            continue
        if current_label is None:
            raise ValueError("contributor note continuation appears before a contributor label")
        notes[current_label].append(stripped)

    for label in labels:
        notes.setdefault(label, [])
    return {label: "\n".join(lines).strip() for label, lines in notes.items()}


def parse_outcome(outcome_path: Path, labels: Sequence[str]) -> dict[str, Any]:
    try:
        text = outcome_path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise ValueError(f"outcome file not found: {outcome_path}") from exc

    header, sections = parse_markdown_sections(text)
    status = parse_prefixed_field(header, "Status:")
    if "|" in status:
        raise ValueError("outcome.md Status still contains the template options")
    if status not in OUTCOME_STATUSES:
        raise ValueError(f"outcome.md Status must be one of: {', '.join(OUTCOME_STATUSES)}")
    if status == "pending":
        raise ValueError("outcome.md Status must be updated from pending before eval")

    assessed_at = parse_prefixed_field(header, "Assessed:")
    if assessed_at == ASSESSED_PLACEHOLDER:
        raise ValueError("outcome.md Assessed must be updated from YYYY-MM-DD before eval")
    try:
        datetime.strptime(assessed_at, "%Y-%m-%d")
    except ValueError as exc:
        raise ValueError("outcome.md Assessed must use YYYY-MM-DD") from exc

    key_contributor = parse_optional_prefixed_field(header, "Key Contributor:", "none")
    if key_contributor.lower() in {"", "none", "null"}:
        key_contributor_value: str | None = None
    elif key_contributor in labels:
        key_contributor_value = key_contributor
    else:
        raise ValueError(f"outcome.md Key Contributor must be one of: {', '.join(labels)}, none")

    useful = require_completed_section(sections, "What Was Useful")
    wrong = require_completed_section(sections, "What Was Wrong Or Misleading")
    key_insight = require_completed_section(sections, "Key Insight")
    contributor_notes = parse_contributor_notes(sections.get("Contributor Notes", ""), labels)
    follow_up = sections.get("Follow-Up", "").strip()

    return {
        "assessed_at": assessed_at,
        "status": status,
        "key_contributor": key_contributor_value,
        "key_insight": key_insight,
        "notes": {
            "what_was_useful": useful,
            "what_was_wrong_or_misleading": wrong,
            "follow_up": None if not follow_up or follow_up == "Pending." else follow_up,
        },
        "contributor_notes": contributor_notes,
    }


def ledger_entries(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    entries: list[dict[str, Any]] = []
    for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"failed to parse ledger line {line_number}: {exc}") from exc
        if not isinstance(entry, dict):
            raise ValueError(f"ledger line {line_number} must contain a JSON object")
        entries.append(entry)
    return entries


def build_ledger_entry(run_dir: Path, manifest: dict[str, Any], outcome: dict[str, Any]) -> dict[str, Any]:
    run_id = manifest.get("run_id")
    if not isinstance(run_id, str) or not run_id:
        raise ValueError("run.json is missing run_id")
    models = manifest.get("models")
    if not isinstance(models, list):
        raise ValueError("run.json is missing models array")
    model_labels: list[str] = []
    for item in models:
        if not isinstance(item, dict) or not isinstance(item.get("label"), str):
            raise ValueError("run.json models entries must include labels")
        model_labels.append(str(item["label"]))

    question_hash_value = manifest.get("question_hash")
    if not isinstance(question_hash_value, str):
        raise ValueError("run.json is missing question_hash")
    topology = manifest.get("topology")
    if not isinstance(topology, str):
        raise ValueError("run.json is missing topology")

    return {
        "run_id": run_id,
        "ledgered_at": utc_now(),
        "assessed_at": outcome["assessed_at"],
        "status": outcome["status"],
        "question_hash": question_hash_value,
        "topology": topology,
        "models": model_labels,
        "key_contributor": outcome["key_contributor"],
        "key_insight": outcome["key_insight"],
        "notes": outcome["notes"],
        "contributor_notes": outcome["contributor_notes"],
        "source_run_dir": str(run_dir),
    }


def eval_run(run_dir: Path) -> int:
    if not run_dir.is_dir():
        print(f"ERROR: run directory not found: {run_dir}", file=sys.stderr)
        return 1
    try:
        manifest = read_json(run_dir / "run.json")
        models = manifest.get("models")
        if not isinstance(models, list):
            raise ValueError("run.json is missing models array")
        labels = tuple(str(item["label"]) for item in models if isinstance(item, dict) and "label" in item)
        if len(labels) != len(models):
            raise ValueError("run.json models entries must include labels")
        outcome = parse_outcome(run_dir / "outcome.md", labels)
        entry = build_ledger_entry(run_dir, manifest, outcome)
        destination = ledger_path()
        existing = ledger_entries(destination)
        if any(item.get("run_id") == entry["run_id"] for item in existing):
            raise ValueError(f"ledger already contains run_id: {entry['run_id']}")
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open("a", encoding="utf-8") as ledger_file:
        ledger_file.write(json.dumps(entry, sort_keys=True) + "\n")
    print(f"Appended ledger entry: {destination}")
    print(f"Run ID: {entry['run_id']}")
    return 0


def model_labels_from_manifest(manifest: dict[str, Any]) -> tuple[str, ...]:
    models = manifest.get("models")
    if not isinstance(models, list):
        raise ValueError("run.json is missing models array")
    labels: list[str] = []
    for item in models:
        if not isinstance(item, dict) or not isinstance(item.get("label"), str):
            raise ValueError("run.json models entries must include labels")
        labels.append(str(item["label"]))
    return tuple(labels)


def source_documents(run_dir: Path, manifest: dict[str, Any]) -> list[dict[str, object]]:
    sources: list[dict[str, object]] = []
    contributors = manifest.get("contributors")
    if not isinstance(contributors, dict):
        raise ValueError("run.json is missing contributors object")
    for label in model_labels_from_manifest(manifest):
        contributor = contributors.get(label)
        if not isinstance(contributor, dict):
            raise ValueError(f"run.json contributors is missing {label}")
        output_path = contributor.get("output") or contributor.get("output_path")
        status_path = contributor.get("status") or contributor.get("status_path")
        if not isinstance(output_path, str) or not isinstance(status_path, str):
            raise ValueError(f"run.json contributor {label} is missing output/status paths")
        raw_file = run_dir / output_path
        status_file = run_dir / status_path
        if not raw_file.is_file():
            raise ValueError(f"raw output not found for {label}: {raw_file}")
        if not status_file.is_file():
            raise ValueError(f"status file not found for {label}: {status_file}")
        sources.append(
            {
                "label": label,
                "output": output_path,
                "status": status_path,
                "citation": f"{label}:{output_path}",
                "bytes": raw_file.stat().st_size,
                "exit_code": contributor.get("exit_code"),
            }
        )
    return sources


def build_concordance(run_dir: Path, manifest: dict[str, Any]) -> dict[str, object]:
    return {
        "schema_version": 1,
        "created_at": utc_now(),
        "run_id": manifest.get("run_id"),
        "mode": "clerical_scaffold",
        "warning": "No claims are generated here. Human synthesis must audit raw outputs directly.",
        "source_documents": source_documents(run_dir, manifest),
        "agreement_candidates": [],
        "material_disagreements": [],
        "unique_claims": [],
        "unsupported_claims": [],
        "possible_next_rounds": [],
    }


def write_synthesis_scaffold(run_dir: Path, manifest: dict[str, Any], concordance_path: Path) -> None:
    sources = source_documents(run_dir, manifest)
    raw_lines = "\n".join(f"- `{source['citation']}`" for source in sources)
    run_id = manifest.get("run_id", "unknown")
    (run_dir / "synthesis.md").write_text(
        f"""# Synthesis

Run: `{run_id}`

Concordance scaffold: `{relative(concordance_path, run_dir)}`

## Convergences

Pending human synthesis. Per bullet: k/n agreeing at blind round 1 (≈ effective votes, n_eff = k/(1+(k−1)·0.4) until measured), cheapest refutation test, status (opinion convergence | verified). Unanimity is a shared-blind-spot alert, not certainty.

## Divergences

Pending human synthesis.

## Draft, audit me

Pending human synthesis.

## Verbatim

{raw_lines}
""",
        encoding="utf-8",
    )


def judge_run(run_dir: Path) -> int:
    if not run_dir.is_dir():
        print(f"ERROR: run directory not found: {run_dir}", file=sys.stderr)
        return 1
    try:
        manifest = read_json(run_dir / "run.json")
        concordance = build_concordance(run_dir, manifest)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    concordance_path = run_dir / "concordance.json"
    write_json(concordance_path, concordance)
    write_synthesis_scaffold(run_dir, manifest, concordance_path)
    print(f"Wrote concordance: {concordance_path}")
    print(f"Wrote synthesis scaffold: {run_dir / 'synthesis.md'}")
    return 0


def parse_profile(profile: str) -> str:
    if profile not in PROFILE_CONFIG:
        raise ValueError(f"unknown profile: {profile}")
    return profile


def run(
    question_file: Path,
    output_dir: Path | None,
    model_arg: str | None,
    profile_arg: str,
    force: bool = False,
) -> int:
    if not question_file.is_file():
        print(f"ERROR: question file not found: {question_file}", file=sys.stderr)
        return 1
    try:
        profile = parse_profile(profile_arg)
        registry = load_model_registry()
        selected_labels = parse_model_labels(model_arg, registry)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    question = question_file.read_text(encoding="utf-8")
    q_hash = question_hash(question)
    run_id = make_run_id(q_hash)
    created_at = utc_now()
    run_dir = output_dir if output_dir is not None else REPO_ROOT / "history" / run_id

    if not force and ((run_dir / "run.json").exists() or (run_dir / "outcome.md").exists()):
        print(
            f"ERROR: output directory already contains a run (use --force to overwrite): {run_dir}",
            file=sys.stderr,
        )
        return 1

    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "raw").mkdir(exist_ok=True)
    (run_dir / "statuses").mkdir(exist_ok=True)
    shutil.copyfile(question_file, run_dir / "question.txt")
    write_templates(run_dir, selected_labels)

    print(f"Quorum workdir: {run_dir}")
    print(f"Run ID: {run_id}")
    print(f"Question: {question[:200]}...")
    print("---")

    results: list[dict[str, object]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(selected_labels)) as executor:
        futures = [
            executor.submit(run_contributor, registry.models[label], question, run_dir)
            for label in selected_labels
        ]
        for future in concurrent.futures.as_completed(futures):
            results.append(future.result())

    results.sort(key=lambda item: selected_labels.index(str(item["label"])))
    manifest = build_manifest(run_id, created_at, q_hash, run_dir, results, profile)
    write_json(run_dir / "run.json", manifest)

    if PROFILE_CONFIG[profile]["auto_concordance"]:
        concordance = build_concordance(run_dir, manifest)
        concordance_path = run_dir / "concordance.json"
        write_json(concordance_path, concordance)
        write_synthesis_scaffold(run_dir, manifest, concordance_path)

    for label in selected_labels:
        status_path = run_dir / "statuses" / f"{label}.status"
        if status_path.is_file():
            print(status_path.read_text(encoding="utf-8").rstrip())

    print("---")
    print("Outputs:")
    for label in selected_labels:
        output_path = run_dir / "raw" / f"{label}.txt"
        print(f"{output_path.stat().st_size} {output_path}")
    print("")
    print(f"Workdir: {run_dir}")

    if all(int(item["exit_code"]) != 0 for item in results):
        print("ERROR: all contributors failed", file=sys.stderr)
        return 1
    return 0


def round_run(round_dir: Path) -> int:
    if not round_dir.is_dir():
        print(f"ERROR: round directory not found: {round_dir}", file=sys.stderr)
        return 1
    prompt_files = sorted(round_dir.glob("*.prompt.txt"))
    if not prompt_files:
        print(f"ERROR: no *.prompt.txt in {round_dir}", file=sys.stderr)
        return 1
    try:
        registry = load_model_registry()
        labels = tuple(pf.name[: -len(".prompt.txt")] for pf in prompt_files)
        validate_model_selection(labels, registry.models)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    print(f"Round dir: {round_dir}")
    results: list[dict[str, object]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(prompt_files)) as executor:
        futures = [
            executor.submit(
                run_contributor,
                registry.models[pf.name[: -len(".prompt.txt")]],
                pf.read_text(encoding="utf-8"),
                round_dir,
                round_dir / f"{pf.name[: -len('.prompt.txt')]}.txt",
                round_dir / f".{pf.name[: -len('.prompt.txt')]}.status",
            )
            for pf in prompt_files
        ]
        for future in concurrent.futures.as_completed(futures):
            results.append(future.result())

    print("--- round complete")
    for label in labels:
        status_file = round_dir / f".{label}.status"
        if status_file.is_file():
            print(status_file.read_text(encoding="utf-8").rstrip())
    print("Outputs:")
    for label in labels:
        out_file = round_dir / f"{label}.txt"
        if out_file.is_file():
            print(f"{out_file.stat().st_size} {out_file}")

    if all(int(item["exit_code"]) != 0 for item in results):
        print("ERROR: all contributors failed", file=sys.stderr)
        return 1
    return 0


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="quorum.py")
    subparsers = parser.add_subparsers(dest="command", required=True)
    run_parser = subparsers.add_parser("run", help="run blind round-1 quorum")
    run_parser.add_argument("--models", help="comma-separated model labels to run")
    run_parser.add_argument("--profile", choices=tuple(PROFILE_CONFIG), default="audit")
    run_parser.add_argument("--force", action="store_true", help="overwrite existing run directory")
    run_parser.add_argument("question_file", type=Path)
    run_parser.add_argument("output_dir", nargs="?", type=Path)
    round_parser = subparsers.add_parser("round", help="run round-2 prompts (<label>.prompt.txt) in parallel")
    round_parser.add_argument("round_dir", type=Path)
    eval_parser = subparsers.add_parser("eval", help="append human outcome to calibration ledger")
    eval_parser.add_argument("run_dir", type=Path)
    judge_parser = subparsers.add_parser("judge", help="write clerical concordance scaffold")
    judge_parser.add_argument("run_dir", type=Path)
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    if args.command == "run":
        return run(args.question_file, args.output_dir, args.models, args.profile, force=args.force)
    if args.command == "round":
        return round_run(args.round_dir)
    if args.command == "eval":
        return eval_run(args.run_dir)
    if args.command == "judge":
        return judge_run(args.run_dir)
    raise AssertionError(f"unhandled command: {args.command}")


if __name__ == "__main__":
    raise SystemExit(main())

