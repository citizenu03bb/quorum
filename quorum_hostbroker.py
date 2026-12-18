"""Hostbroker companion plugin for agent-quorum.

Exposes approved multi-LLM quorum runs (quorum_request, quorum_run,
quorum_status, quorum_read) to a sandboxed agent via nanobot-host-broker.
Because quorum runs cost API credits, quorum_request sends a one-time approval
code to the owner on Telegram and quorum_run only starts with that code.
"""

from __future__ import annotations

import os
import re
import secrets
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

RUN_ID_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,31})?-\d{8}-\d{6}-[0-9a-f]{6}$")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}$")
MODELS_RE = re.compile(r"^[a-z0-9.-]+(,[a-z0-9.-]+)*$")


def _resolve_dir(options: dict | None = None) -> Path:
    """Data folder (models.yaml, history/). The code that runs is always the
    installed quorum module next to this plugin, never a copy in this folder."""
    raw = (options or {}).get("dir")
    if raw:
        return Path(str(raw)).expanduser()
    return Path(__file__).resolve().parent


def _agent_prefix(agent: str | None) -> str:
    cleaned = re.sub(r"[^a-z0-9-]+", "-", (agent or "").lower()).strip("-")[:32].strip("-")
    return cleaned or "agent"


META = {
    "name": "quorum",
    "summary": "Approved multi-LLM quorum runs (blind deliberation across frontier models).",
    "extra": None,
    "options": {
        "dir": {
            "type": "read_dir",
            "required": False,
            "default": str(Path(__file__).resolve().parent),
            "description": "Data folder with models.yaml (and git-readonly.ts); runs go to its history/. "
            "Quorum's code is the installed agent-quorum release, not files from this folder.",
        },
    },
    "manual_steps": [
        "Configure API keys (e.g. OPENROUTER_API_KEY) in the broker env_file or environment.",
        "Point the dir option at a folder holding models.yaml (e.g. the quorum repo checkout).",
    ],
}


def check_prereqs(options: dict | None = None) -> list[dict]:
    """Verify that models.yaml exists in the configured data folder."""
    models = _resolve_dir(options) / "models.yaml"
    ok = models.is_file() and os.access(models, os.R_OK)
    if ok:
        detail = f"found at {models}"
    elif models.exists():
        detail = f"{models} is not a readable file"
    else:
        detail = f"{models} not found"
    return [
        {
            "name": "models.yaml",
            "ok": ok,
            "detail": detail,
        }
    ]


def _pid_alive(pid: int) -> bool:
    try:
        cmdline = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return False
    return b"quorum" in cmdline


def register(broker, options: dict) -> None:
    from hostbroker import approvals, core
    from hostbroker.core import settings

    quorum_dir = _resolve_dir(options)
    history = quorum_dir / "history"
    runs_file = settings.state_dir / "quorum-runs.json"

    def _run_dir(run_id: str) -> Path:
        if not RUN_ID_RE.fullmatch(run_id):
            raise ValueError("unknown run_id")
        path = history / run_id
        if not path.is_dir():
            raise ValueError("unknown run_id")
        return path

    @broker.tool()
    def quorum_request(question: str) -> str:
        """Ask {owner} to approve a quorum run (about 10 frontier models, several dollars per run).

        Sends {owner} a one-time code on Telegram with the start of the question. Do this
        only after auditing the question (one clear question, all needed context,
        no leading framing). Then tell {owner} a code was sent; when {owner} gives you the
        code in the chat, call quorum_run with the returned request_id and that code.
        Never guess or invent a code.
        """
        question = question.strip()
        if len(question) < 40:
            return "question too short: state the whole problem with its context"
        excerpt = question if len(question) <= 500 else question[:500] + "…"
        header = core.fill(core.t(
            en="{agent} requests a quorum run (~10 frontier models, several dollars in API credits).\n\nQuestion: ",
            fr="{agent} demande un quorum (~10 modèles, plusieurs dollars de crédit API).\n\nQuestion : ",
        ))
        try:
            request_id = approvals.request(
                "quorum",
                {"question": question},
                question[:200],
                header + excerpt,
            )
        except approvals.ApprovalError as exc:
            return str(exc)
        return approvals.sent_note("quorum", request_id, "quorum_run", "run the quorum")

    @broker.tool()
    def quorum_run(request_id: str, code: str, models: str = "") -> str:
        """Start an approved quorum run in the background. Needs the code {owner} gave you.

        models: optional comma-separated labels (e.g. "gemini,codex,kimi"); empty =
        default lineup. Returns a run_id; poll quorum_status every few minutes
        (a run takes several minutes), then read outputs with quorum_read.
        """
        if models and not MODELS_RE.fullmatch(models):
            return "models must be comma-separated labels"
        runs = core.read_json(runs_file, {})
        for rid, info in runs.items():
            if _pid_alive(info.get("pid", -1)):
                return f"a quorum is already running ({rid}); wait for it to finish"
        try:
            req = approvals.check("quorum", request_id, code)  # one-time code
        except approvals.ApprovalError as exc:
            return str(exc)

        prefix = _agent_prefix(settings.agent)
        run_id = f"{prefix}-{datetime.now():%Y%m%d-%H%M%S}-{secrets.token_hex(3)}"
        work = settings.state_dir / "runs" / run_id
        empty_cwd = work / "cwd"  # contributors review nothing: no repo, no $HOME
        empty_cwd.mkdir(parents=True, exist_ok=True)
        qfile = work / "question.txt"
        qfile.write_text(req["question"] + "\n")
        env = {**os.environ, **core.env_file_values(), "QUORUM_HOME": str(quorum_dir)}
        env.pop("PYTHONPATH", None)  # run the installed release, not a checkout on the path
        argv = [
            sys.executable,
            "-m",
            "quorum",
            "run",
            *(["--models", models] if models else []),
            str(qfile),
            str(history / run_id),
        ]
        with open(work / "runner.log", "w") as log:
            proc = subprocess.Popen(
                argv,
                cwd=str(empty_cwd),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        runs[run_id] = {"pid": proc.pid, "started": time.time()}
        core.write_json(runs_file, runs)
        return f"run_id={run_id} started. Check quorum_status in a few minutes."

    @broker.tool()
    def quorum_status(run_id: str) -> str:
        """Report whether a quorum run is still going, and each contributor's status and output size."""
        info = core.read_json(runs_file, {}).get(run_id)
        if not info:
            return "unknown run_id"
        running = _pid_alive(info.get("pid", -1))
        lines = [
            f"{run_id}: {'running' if running else 'finished'} "
            f"({int(time.time() - info.get('started', time.time())) // 60} min)"
        ]
        path = history / run_id
        if path.is_dir():
            for st in sorted((path / "statuses").glob("*.status")):
                raw = path / "raw" / f"{st.stem}.txt"
                size = raw.stat().st_size if raw.exists() else 0
                lines.append(f"- {st.stem}: {st.read_text().strip()[:120]} ({size} bytes)")
        elif not running:
            log = settings.state_dir / "runs" / run_id / "runner.log"
            tail = log.read_text()[-1500:] if log.exists() else ""
            lines.append(f"no run directory was created. Runner log tail:\n{tail}")
        return "\n".join(lines)

    @broker.tool(trust="untrusted", effect="read")
    def quorum_read(run_id: str, name: str, offset: int = 0, max_chars: int = 15000) -> str:
        """Read part of a quorum run's output.

        name: a contributor label (its raw answer, e.g. "codex"), or "question",
        "question-audit" or "run". Long answers come in parts: pass the returned
        next offset to continue.
        """
        try:
            path = _run_dir(run_id)
        except ValueError as exc:
            return str(exc)
        if not NAME_RE.fullmatch(name):
            return "invalid name"
        fixed = {"question": "question.txt", "question-audit": "question-audit.md", "run": "run.json"}
        target = path / fixed[name] if name in fixed else path / "raw" / f"{name}.txt"
        if not target.is_file():
            return f"no such output: {name}"
        text = target.read_text(errors="replace")
        max_chars = max(1000, min(max_chars, settings.max_output))
        offset = max(0, offset)
        part = text[offset:offset + max_chars]
        end = offset + len(part)
        more = f"\n[next offset: {end} of {len(text)}]" if end < len(text) else "\n[end]"
        return part + more

    broker.approval_kind("quorum", "quorum_run")
