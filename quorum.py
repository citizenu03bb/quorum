#!/usr/bin/env python3
"""Durable Quorum round-1 runner."""

from __future__ import annotations

import argparse
import atexit
import base64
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


def quorum_home() -> Path:
    """Data folder: models.yaml, git-readonly.ts, history/ and calibration/.

    QUORUM_HOME (or `quorum --home DIR`) points an installed release at a data
    folder; without it the folder holding quorum.py is used, as in a repo checkout.
    """
    override = os.environ.get("QUORUM_HOME")
    return Path(override).expanduser() if override else REPO_ROOT


def model_registry_path() -> Path:
    override = os.environ.get("QUORUM_MODELS_PATH")
    return Path(override) if override else quorum_home() / "models.yaml"


def ledger_path() -> Path:
    override = os.environ.get("QUORUM_LEDGER_PATH")
    return Path(override) if override else quorum_home() / "calibration" / "ledger.jsonl"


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
    quorum_root = str(quorum_home())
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
    # Reviewing $HOME, /, /run, a credential dir, ... would hand contributors what
    # the sandbox hides: run them in an empty dir instead.
    return _is_unsafe_review_root(cwd)


# Contributors get an allowlisted environment: the parent's env may carry tokens
# (SSH agent socket, messaging tokens, provider keys) that a prompt-injected
# contributor could read via /proc/self/environ and send to its provider.
# Provider auth comes from the per-run agent dir instead (see _stage_agent_dir).
# Extra names can be passed with QUORUM_SANDBOX_ENV_PASS=NAME1,NAME2.
_CONTRIBUTOR_ENV_ALLOWLIST = frozenset(
    {
        "PATH",
        "USER",
        "LOGNAME",
        "SHELL",
        "LANG",
        "LANGUAGE",
        "TERM",
        "TZ",
        "NO_COLOR",
        "COLORTERM",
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
    # The sandbox mounts the agent dir at the resolved home path, and only /tmp
    # is a writable scratch dir inside it.
    env["HOME"] = str(Path.home().resolve())
    env["TMPDIR"] = "/tmp"
    env["GIT_OPTIONAL_LOCKS"] = "0"
    env["GIT_PAGER"] = "cat"
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_CONFIG_GLOBAL"] = "/dev/null"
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
# hidden inside the sandbox; these also make a review root unsafe (a cwd inside
# them gets an empty dir) and keep an install-dir mount from covering them.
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

# Per runner: agent dir relative to $HOME. The sandbox gets a throwaway staged
# copy holding only what this call needs (see _stage_agent_dir).
_RUNNER_AGENT_DIRS: dict[str, str] = {
    "pi": ".pi/agent",
    "codex": ".codex",
    "claude": ".claude",
}

# codex config.toml keys worth keeping. Other top-level keys can point at tables
# that are dropped (profile, model_provider) or at a hidden keyring.
_CODEX_CONFIG_KEYS = frozenset(
    {"model", "model_reasoning_effort", "model_reasoning_summary", "model_verbosity", "service_tier", "personality"}
)


def _argv_option(argv: Sequence[str], name: str) -> str | None:
    for idx, token in enumerate(argv):
        if token == name and idx + 1 < len(argv):
            return argv[idx + 1]
        if token.startswith(name + "="):
            return token.split("=", 1)[1]
    return None


def _write_private(path: Path, data: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)


def _write_private_json(path: Path, data: object) -> None:
    _write_private(path, json.dumps(data).encode("utf-8"))


def _read_json(path: Path) -> object | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _stage_agent_dir(runner_name: str, argv: Sequence[str], real_dir: Path, stage_dir: Path) -> None:
    """Fill the agent stage with the minimum the runner needs.

    stage_dir/agent is mounted read-write at the agent dir and discarded after the
    run. OAuth credentials are copies; _write_back_credentials returns a refreshed
    token to the host only if it is for the same account (stage_dir/writeback.json)."""
    agent = stage_dir / "agent"
    agent.mkdir(mode=0o700, exist_ok=True)
    writeback: list[dict[str, str]] = []

    def stage_credential(kind: str, name: str, staged_data: object) -> None:
        source = real_dir / name
        try:
            host_bytes = source.read_bytes()
        except OSError:
            return
        _write_private_json(agent / name, staged_data)
        writeback.append(
            {
                "kind": kind,
                "staged": str(agent / name),
                "host": str(source.resolve()),
                "host_sha256": hashlib.sha256(host_bytes).hexdigest(),
            }
        )

    if runner_name == "pi":
        # pi keeps every provider's key in one auth.json: give the contributor only
        # the entry for the provider it was launched with.
        provider = _argv_option(argv, "--provider")
        auth = _read_json(real_dir / "auth.json")
        if provider is not None and isinstance(auth, dict):
            _write_private_json(agent / "auth.json", {provider: auth[provider]} if provider in auth else {})
        models = _read_json(real_dir / "models.json")
        if provider is not None and isinstance(models, dict):
            providers = models.get("providers", {})
            if isinstance(providers, dict):
                kept = {provider: providers[provider]} if provider in providers else {}
                _write_private_json(agent / "models.json", {"providers": kept})
    elif runner_name == "codex":
        # Keep a few top-level settings; drop every table (MCP servers, plugins,
        # hooks, memories, project trust) and keys that reference them.
        try:
            lines = (real_dir / "config.toml").read_text(encoding="utf-8").splitlines()
        except OSError:
            lines = []
        kept_lines: list[str] = []
        for line in lines:
            if line.lstrip().startswith("["):
                break
            match = re.match(r"^([A-Za-z0-9_-]+)\s*=\s*(\"[^\"\n]*\"|'[^'\n]*'|[A-Za-z0-9_.+-]+)\s*(#.*)?$", line)
            if match and match.group(1) in _CODEX_CONFIG_KEYS:
                kept_lines.append(line)
        _write_private(agent / "config.toml", ("\n".join(kept_lines) + ("\n" if kept_lines else "")).encode("utf-8"))
        auth = _read_json(real_dir / "auth.json")
        if isinstance(auth, dict):
            stage_credential("codex", "auth.json", auth)
    elif runner_name == "claude":
        # .credentials.json also holds MCP servers' OAuth tokens: stage only the
        # Claude login.
        creds = _read_json(real_dir / ".credentials.json")
        if isinstance(creds, dict) and isinstance(creds.get("claudeAiOauth"), dict):
            stage_credential("claude", ".credentials.json", {"claudeAiOauth": creds["claudeAiOauth"]})
    if writeback:
        _write_private_json(stage_dir / "writeback.json", writeback)


def _jwt_claims(token: object) -> dict[str, Any]:
    """Unverified JWT payload. Only used to compare account identity: a forged
    token for the same account is rejected by the provider anyway."""
    if not isinstance(token, str) or token.count(".") != 2:
        return {}
    payload = token.split(".")[1]
    payload += "=" * (-len(payload) % 4)
    try:
        claims = json.loads(base64.urlsafe_b64decode(payload))
    except (ValueError, TypeError):
        return {}
    return claims if isinstance(claims, dict) else {}


def _codex_identity(auth: object) -> tuple[object, ...] | None:
    if not isinstance(auth, dict) or not isinstance(auth.get("tokens"), dict):
        return None
    tokens = auth["tokens"]
    ids = []
    for name in ("id_token", "access_token"):
        claims = _jwt_claims(tokens.get(name))
        openai = claims.get("https://api.openai.com/auth")
        ids.append((claims.get("sub"), openai.get("chatgpt_account_id") if isinstance(openai, dict) else None))
    if not tokens.get("account_id") or not all(sub and account for sub, account in ids):
        return None
    return (auth.get("auth_mode"), auth.get("OPENAI_API_KEY"), tokens.get("account_id"), *ids)


def _claude_identity(creds: object) -> tuple[object, ...] | None:
    oauth = creds.get("claudeAiOauth") if isinstance(creds, dict) else None
    if not isinstance(oauth, dict) or not oauth.get("accountUuid") or not oauth.get("refreshToken"):
        return None
    return (oauth.get("accountUuid"), oauth.get("organizationUuid"))


def _write_back_credentials(stage_dir: Path) -> None:
    """Return refreshed OAuth tokens from the stage to the host.

    Only when the host file is unchanged since staging (no concurrent refresh to
    clobber) and the staged token belongs to the same account, so a contributor
    cannot swap in another account's tokens for later unsandboxed sessions."""
    manifest = _read_json(stage_dir / "writeback.json")
    if not isinstance(manifest, list):
        return
    for entry in manifest:
        if not isinstance(entry, dict):
            continue
        staged, host = Path(str(entry.get("staged"))), Path(str(entry.get("host")))
        new = _read_json(staged)
        try:
            host_bytes = host.read_bytes()
        except OSError:
            continue
        if hashlib.sha256(host_bytes).hexdigest() != entry.get("host_sha256"):
            continue
        try:
            old = json.loads(host_bytes)
        except ValueError:
            continue
        merged: object | None = None
        if entry.get("kind") == "codex":
            identity = _codex_identity(old)
            if identity is not None and _codex_identity(new) == identity:
                merged = new
        elif entry.get("kind") == "claude":
            identity = _claude_identity(old)
            if identity is not None and _claude_identity(new) == identity and isinstance(old, dict):
                merged = {**old, "claudeAiOauth": new["claudeAiOauth"]}  # type: ignore[index]
        if merged is None or merged == old:
            continue
        fd, tmp_name = tempfile.mkstemp(prefix=f".{host.name}.", dir=host.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(merged, handle, indent=2)
            os.chmod(tmp_name, 0o600)
            os.replace(tmp_name, host)
        except OSError:
            Path(tmp_name).unlink(missing_ok=True)


def _runner_install_root(executable: Path, home: Path) -> Path | None:
    """Directory holding the runner's code, for re-exposing it under a hidden $HOME.

    An npm package root (node_modules/<pkg>), else the nearest package.json, else
    the executable's dir, or its parent for a deep .../bin (a release dir like
    ~/.codex/packages/.../<version>/bin). A shallow ~/<dir>/bin is never widened
    to ~/<dir>, which may hold unrelated projects."""
    if not _is_under(executable, home):
        return None
    parts = executable.parts
    if "node_modules" in parts:
        idx = len(parts) - 1 - parts[::-1].index("node_modules")
        end = idx + (3 if idx + 1 < len(parts) and parts[idx + 1].startswith("@") else 2)
        if end < len(parts):
            return Path(*parts[:end])
    for ancestor in executable.parents:
        if ancestor == home or not _is_under(ancestor, home):
            break
        if (ancestor / "package.json").is_file():
            return ancestor
    parent = executable.parent
    if parent.name == "bin" and len(parent.parent.relative_to(home).parts) >= 2:
        return parent.parent
    return parent


_STAGE_ROOT: Path | None = None


def _stage_root() -> Path:
    """Private parent for all per-contributor stage dirs and project snapshots,
    hidden in every sandbox.

    Contributors share one UID, so file modes do not keep one contributor's
    staged credentials from another; hiding does. It lives in the per-user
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


# Hidden wholesale in every sandbox, besides /tmp and $HOME: other users' homes,
# host service sockets (Docker, snapd, D-Bus, systemd live in /run; a contributor
# with a shell could drive them), logs readable through the adm group, crash
# dumps and mail.
_SYSTEM_HIDDEN_ROOTS = (
    "/home",
    "/root",
    "/media",
    "/mnt",
    "/run",
    "/srv",
    "/var/tmp",
    "/var/snap",
    "/var/log",
    "/var/crash",
    "/var/mail",
    "/var/spool",
)
# Never reviewable, not even a subdir: they hold sockets, logs or kernel state.
_NEVER_REVIEWED_ROOTS = ("/run", "/proc", "/sys", "/dev", "/var/log", "/var/crash", "/var/mail", "/var/spool")


def _hidden_roots() -> list[Path]:
    home = Path.home().resolve()
    # $HOME and its parent (other users' homes when $HOME is not under /home).
    roots = [home, home.parent, *(Path(path) for path in _SYSTEM_HIDDEN_ROOTS)]
    for name in ("XDG_RUNTIME_DIR", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME"):
        if os.environ.get(name):
            roots.append(Path(os.environ[name]))
    resolved: list[Path] = []
    for hidden in roots:
        if hidden.is_dir():
            hidden = hidden.resolve()
            if hidden != Path("/") and hidden not in resolved:
                resolved.append(hidden)
    # Parents first, and skip roots a parent already hides.
    resolved.sort(key=lambda path: len(path.parts))
    return [path for idx, path in enumerate(resolved) if not any(_is_under(path, p) for p in resolved[:idx])]


def _protected_paths() -> list[Path]:
    """Paths a review root must not be inside and an install mount must not cover."""
    home = Path.home()
    paths: list[Path] = []
    for rel in _HOME_SECRET_PATHS:
        paths += [home / rel, (home / rel).resolve()]
    repo = quorum_home().resolve()
    paths += [repo / "history", repo / "calibration"]
    if _STAGE_ROOT is not None:
        paths.append(_STAGE_ROOT)
    return paths


def _is_unsafe_review_root(path: Path) -> bool:
    """True when snapshotting path would undo what the sandbox hides: /, $HOME or
    another hidden root or an ancestor of one, anything under /run, /var/log, the
    runtime dir, a credential dir, quorum's history/calibration or the stage root.
    Contributors then get an empty cwd."""
    path = path.resolve()
    if path == Path("/"):
        return True
    guarded = [*_hidden_roots(), Path("/tmp").resolve(), Path.home().resolve()]
    if any(_is_under(hidden, path) for hidden in guarded):
        return True
    never = [Path(root).resolve() for root in _NEVER_REVIEWED_ROOTS]
    runtime_dir = os.environ.get("XDG_RUNTIME_DIR")
    if runtime_dir:
        never.append(Path(runtime_dir).resolve())
    return any(_is_under(path, root) for root in [*never, *_protected_paths()])


# Secret-looking files and dirs inside a reviewed project, left out of its
# snapshot whether tracked or not (a committed .env template filled in locally
# holds live keys). Matched case-insensitively.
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
_PROJECT_SECRET_DIRS = frozenset({".ssh", ".aws", ".gnupg", ".azure", ".kube", ".docker", ".password-store"})
_PROJECT_SECRET_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".kdbx", ".tfstate", ".tfstate.backup")
_ENV_TEMPLATE_SUFFIXES = (".example", ".sample", ".template", ".dist", ".defaults")
_PROJECT_WALK_SKIP = frozenset({".git", "node_modules", ".venv", "venv", "__pycache__"})
_PROJECT_WALK_LIMIT = 200_000
_SNAPSHOT_MAX_BYTES = 2 * 1024**3
_SANDBOX_GIT_DIR = "/tmp/.quorum-git"


def _is_secret_name(name: str) -> bool:
    name = name.lower()
    if name in _PROJECT_SECRET_NAMES or name.endswith(_PROJECT_SECRET_SUFFIXES):
        return True
    return name.startswith(".env.") and not name.endswith(_ENV_TEMPLATE_SUFFIXES)


def _is_secret_path(rel: str) -> bool:
    parts = Path(rel).parts
    return bool(parts) and (_is_secret_name(parts[-1]) or any(p.lower() in _PROJECT_SECRET_DIRS for p in parts))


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
    if sep == "\n":
        return [completed.stdout.removesuffix("\n")] if completed.stdout else None
    return [entry for entry in completed.stdout.split(sep) if entry]


def _git_path(cwd: Path, flag: str) -> Path | None:
    lines = _git_lines(cwd, "rev-parse", "--path-format=absolute", flag, sep="\n")
    return Path(lines[0]).resolve() if lines else None


def _validated_git_dirs(cwd: Path) -> tuple[Path, Path, Path] | None:
    """(worktree top, git dir, common dir) of the checkout containing cwd.

    None outside git, or when the checkout's top is itself an unsafe root (a
    dotfiles repo at $HOME). Raises when git cannot inspect a checkout, or when
    its git dir does not belong to it: a crafted `.git` file pointing at another
    repository (gitdir: ~/.password-store/.git) must not mount that one."""
    top = _git_path(cwd, "--show-toplevel")
    git_dir = _git_path(cwd, "--absolute-git-dir")
    common_dir = _git_path(cwd, "--git-common-dir")
    if top is None or git_dir is None or common_dir is None:
        markers = [a for a in (cwd, *cwd.parents) if (a / ".git").exists() and not _is_unsafe_review_root(a)]
        if markers:
            raise RuntimeError(f"git cannot inspect {cwd}; refusing to expose it to contributors")
        return None
    if _is_unsafe_review_root(top):
        return None
    owned = any(
        _is_under(git_dir, ancestor / ".git") for ancestor in (top, *top.parents) if not _is_unsafe_review_root(ancestor)
    )
    if not owned:
        # A linked worktree elsewhere: its git dir must point back at this checkout.
        try:
            back = Path((git_dir / "gitdir").read_text(encoding="utf-8").strip()).resolve()
        except OSError:
            back = None
        owned = (
            back == (top / ".git").resolve()
            and git_dir.parent.name == "worktrees"
            and git_dir.parent.parent == common_dir
        )
    if not owned or any(_is_under(common_dir, p) for p in _protected_paths()):
        raise RuntimeError(f"git dir {git_dir} does not belong to {top}; refusing to expose it to contributors")
    return top, git_dir, common_dir


def _project_files(root: Path, in_git: bool, excluded: Sequence[Path], budget: list[int]) -> list[str]:
    """Relative paths to copy into a snapshot of root: tracked and untracked,
    non-ignored files (all files outside git), minus secret-looking ones, nested
    repos recursed. Fails closed when it cannot enumerate root."""

    def spend(count: int) -> None:
        budget[0] -= count
        if budget[0] < 0:
            raise RuntimeError(
                f"{root} holds more than {_PROJECT_WALK_LIMIT} files; refusing to expose it unscanned "
                "(run quorum from the project directory)"
            )

    def keep(rel: str) -> bool:
        return not _is_secret_path(rel) and not any(_is_under(root / rel, path) for path in excluded)

    files: list[str] = []
    if in_git:
        listed = _git_lines(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
        if listed is None:
            raise RuntimeError(f"cannot list files in {root}; refusing to expose it to contributors")
        spend(len(listed))
        for rel in dict.fromkeys(entry.rstrip("/") for entry in listed):
            path = root / rel
            if not keep(rel) or path.is_symlink() or not path.is_dir():
                if keep(rel):
                    files.append(rel)
                continue
            # A submodule or nested repository: recurse with its own ignore rules.
            nested_git = (path / ".git").exists() and _git_path(path, "--show-toplevel") == path.resolve()
            if (path / ".git").exists() and not nested_git:
                raise RuntimeError(f"git cannot inspect {path}; refusing to expose it to contributors")
            files += [f"{rel}/{sub}" for sub in _project_files(path, nested_git, excluded, budget)]
        return files
    for dirpath, dirnames, filenames in os.walk(root):
        base = Path(dirpath)
        rel_base = base.relative_to(root)
        dirnames[:] = [
            d
            for d in dirnames
            if d not in _PROJECT_WALK_SKIP and keep(str(rel_base / d)) and not (base / d).is_symlink()
        ]
        # Symlinked dirs are kept as links, not followed.
        links = [d for d in os.listdir(base) if (base / d).is_symlink() and (base / d).is_dir()]
        spend(len(filenames) + len(links))
        for name in [*filenames, *links]:
            rel = str(rel_base / name) if str(rel_base) != "." else name
            if keep(rel):
                files.append(rel)
    return files


def _shadow_git(snapshot: Path, git_dir: Path, common_dir: Path) -> None:
    """Minimal git dir for the snapshot: HEAD, index and refs copied, a generated
    config holding only repository-format keys (no remotes, credentials, diff
    drivers, pagers or hooks), and objects/ left as a mountpoint for the real,
    read-only object store."""
    shadow = snapshot / "git"
    shadow.mkdir()
    for name in ("HEAD", "index"):
        if (git_dir / name).is_file():
            shutil.copy2(git_dir / name, shadow / name)
    for name in ("packed-refs", "shallow"):
        if (common_dir / name).is_file():
            shutil.copy2(common_dir / name, shadow / name)
    for name in ("refs", "reftable"):
        if (common_dir / name).is_dir():
            shutil.copytree(common_dir / name, shadow / name, symlinks=True)
    (shadow / "refs").mkdir(exist_ok=True)
    (shadow / "objects").mkdir()
    listed = _git_lines(common_dir, "config", "--file", str(common_dir / "config"), "--list", "-z")
    if listed is None:
        raise RuntimeError(f"cannot read {common_dir / 'config'}; refusing to expose it to contributors")
    sections: dict[str, list[str]] = {}
    for entry in listed:
        key, _sep, value = entry.partition("\n")
        section, _dot, name = key.partition(".")
        allowed = (section == "core" and name in {"repositoryformatversion", "ignorecase", "precomposeunicode", "symlinks"}) or (
            section == "extensions" and name in {"objectformat", "refstorage", "compatobjectformat"}
        )
        if allowed and re.fullmatch(r"[A-Za-z0-9_.-]+", value):
            sections.setdefault(section, []).append(f"\t{name} = {value}")
    sections.setdefault("core", []).append("\tbare = false")
    text = "".join(f"[{section}]\n" + "\n".join(lines) + "\n" for section, lines in sections.items())
    (shadow / "config").write_text(text, encoding="utf-8")


_SNAPSHOTS: dict[tuple[Path, ...], tuple[Path, Path, Path | None]] = {}
_SNAPSHOT_LOCK = threading.Lock()


def _project_snapshot(cwd: Path, run_dir: Path) -> tuple[Path, Path, Path | None]:
    """Read-only copy of the reviewed project, built once per run and shared by
    contributors: (top, snapshot dir, real objects dir or None).

    Contributors read a copy, not the live tree, so a secret saved or a file
    created on the host during the run never reaches them (a mask over a live
    file is detached by an atomic rename)."""
    key = (cwd, run_dir)
    with _SNAPSHOT_LOCK:
        cached = _SNAPSHOTS.get(key)
        if cached is not None and cached[1].is_dir():
            return cached
        git_dirs = _validated_git_dirs(cwd)
        top = git_dirs[0] if git_dirs is not None else cwd
        snapshot = Path(tempfile.mkdtemp(prefix="snapshot-", dir=_stage_root()))
        tree = snapshot / "tree"
        tree.mkdir()
        # Credential dirs inside the reviewed tree (reviewing ~/.config) stay out too.
        excluded = [run_dir, _stage_root(), *_protected_paths()]
        files = _project_files(top, git_dirs is not None, excluded, [_PROJECT_WALK_LIMIT])
        total = 0
        for rel in files:
            source, dest = top / rel, tree / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            if source.is_symlink():
                os.symlink(os.readlink(source), dest)
            elif source.is_file():
                total += source.stat().st_size
                if total > _SNAPSHOT_MAX_BYTES:
                    raise RuntimeError(f"{top} is larger than {_SNAPSHOT_MAX_BYTES} bytes; refusing to snapshot it")
                shutil.copy2(source, dest)
        (tree / cwd.relative_to(top)).mkdir(parents=True, exist_ok=True)
        objects = None
        if git_dirs is not None:
            _top, git_dir, common_dir = git_dirs
            _shadow_git(snapshot, git_dir, common_dir)
            (tree / ".git").write_text(f"gitdir: {_SANDBOX_GIT_DIR}\n", encoding="utf-8")
            objects = common_dir / "objects"
        result = (top, snapshot, objects)
        _SNAPSHOTS[key] = result
        return result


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
      1. read-only /, fresh /dev, /proc and /tmp, new session (no access to the
         controlling terminal);
      2. hide $HOME, /home, /root, /run, /var/tmp, /var/snap, /var/log, /var/crash,
         /var/mail, /var/spool, /srv, /media, /mnt and XDG dirs; bring back the
         DNS stub;
      3. mount the runner's staged agent dir (read-write, discarded after the run);
      4. re-expose read-only the runner's install dir and script interpreter,
         never a dir covering $HOME, credentials, the project, run_dir or stages;
      5. mount read-only a snapshot of the reviewed project at its path, with a
         shadow git dir over the real object store; quorum's git-readonly.ts.
    The network stays shared: contributors must reach their provider API. That
    also leaves abstract Unix sockets (e.g. X11's @/tmp/.X11-unix/X0) reachable.
    """
    bwrap_bin = ensure_bwrap()
    if bwrap_bin is None:
        return list(argv)

    resolved_cwd = target_cwd.resolve()
    resolved_repo = quorum_home().resolve()
    resolved_run_dir = run_dir.resolve()
    home = Path.home().resolve()
    runner_name = Path(argv[0]).name if argv else ""
    if _is_unsafe_review_root(resolved_cwd):
        raise RuntimeError(f"refusing to expose {resolved_cwd} to contributors")

    bwrap_cmd: list[str] = [
        bwrap_bin,
        "--new-session",
        "--unshare-pid",
        "--unshare-ipc",
        "--unshare-uts",
        "--unshare-cgroup-try",
        "--die-with-parent",
        "--ro-bind",
        "/",
        "/",
        "--dev",
        "/dev",
        "--proc",
        "/proc",
        "--tmpfs",
        "/tmp",
    ]

    # 2. Hide homes, sockets, logs, extra mounts.
    hidden_roots = _hidden_roots()
    for hidden in hidden_roots:
        bwrap_cmd.extend(["--tmpfs", str(hidden)])
    # /etc/resolv.conf usually points into /run (systemd-resolved stub).
    resolv = Path("/etc/resolv.conf").resolve()
    if resolv.is_file() and any(_is_under(resolv, hidden) for hidden in hidden_roots):
        bwrap_cmd.extend(["--ro-bind", str(resolv), str(resolv)])

    top, snapshot, objects = _project_snapshot(resolved_cwd, resolved_run_dir)

    # 3. Runner's own agent dir: staged copy holding only what this call needs.
    rel_agent = _RUNNER_AGENT_DIRS.get(runner_name)
    agent_path = home / rel_agent if rel_agent is not None else None
    if agent_path is not None and stage_dir is not None and agent_path.is_dir():
        _stage_agent_dir(runner_name, argv, agent_path.resolve(), stage_dir)
        bwrap_cmd.extend(["--bind", str(stage_dir / "agent"), str(agent_path)])

    # 4. Runner install dir (e.g. ~/.npm-global/.../pi-coding-agent), its PATH
    # entry, and its script interpreter (e.g. node under ~/.nvm).
    inner_argv = list(argv)
    guarded = [home, *_protected_paths(), resolved_run_dir, _stage_root(), resolved_repo, top]
    if agent_path is not None:
        guarded += [agent_path, agent_path.resolve()]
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
        if install_root is not None:
            if any(_is_under(path, install_root) for path in guarded):
                install_root = executable
            bwrap_cmd.extend(["--ro-bind", str(install_root), str(install_root)])
        if launcher == executable or not _is_under(launcher, home):
            continue
        if install_root is not None and _is_under(launcher, install_root):
            continue  # the launcher (maybe a relative symlink) came with the mount
        if _is_under(launcher, top):
            if idx == 0:
                inner_argv[0] = str(executable)
            continue
        bwrap_cmd.extend(["--symlink", str(executable), str(launcher)])

    # 5. The project snapshot, its shadow git dir, and pi's git extension.
    bwrap_cmd.extend(["--ro-bind", str(snapshot / "tree"), str(top)])
    if objects is not None:
        bwrap_cmd.extend(["--ro-bind", str(snapshot / "git"), _SANDBOX_GIT_DIR])
        bwrap_cmd.extend(["--ro-bind", str(objects), f"{_SANDBOX_GIT_DIR}/objects"])
    extension = resolved_repo / "git-readonly.ts"
    if extension.is_file() and not _is_under(extension, top):
        bwrap_cmd.extend(["--ro-bind", str(extension), str(extension)])

    if runner_name == "codex":
        # codex's own read-only sandbox cannot start inside bwrap on Ubuntu 24.04+:
        # AppArmor's bwrap-userns-restrict profile moves bwrap's children into
        # unpriv_bwrap, which denies nested user namespaces, and codex's legacy
        # landlock mode now also requires bubblewrap. So codex runs with its sandbox
        # off and the outer bwrap is the boundary. Its shell tool keeps network
        # access, so the only secret it can reach is its own OpenAI token.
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
            try:
                if should_isolate_cwd(model, run_dir):
                    with tempfile.TemporaryDirectory(prefix=f"quorum-{model.label}-", dir="/tmp") as isolated_cwd:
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
            finally:
                _write_back_credentials(Path(stage_dir))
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
    run_dir = output_dir if output_dir is not None else quorum_home() / "history" / run_id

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
    parser.add_argument(
        "--home",
        type=Path,
        help="data folder with models.yaml and history/ (default: $QUORUM_HOME, else the folder of quorum.py)",
    )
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
    if args.home is not None:
        os.environ["QUORUM_HOME"] = str(args.home.expanduser().resolve())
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

