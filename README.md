# Quorum

Blind multi-LLM deliberation, divergence mapping, and empirical calibration runner for high-entropy architectural and methodological decisions.

## Why

Single-model consultations suffer from framing absorption, correlated blind spots, and premature convergence. Standard multi-agent debate frameworks often make this worse by letting agents read each other immediately or collapsing disagreement through majority voting.

Quorum enforces four structural invariants:

1. **Pre-launch question audit**: Before invoking any model, the question is audited against authoritative project specifications to eliminate smuggled assumptions, unverified carrier terms, and double-interpretation phrasing.
2. **Blind, isolated Round 1 with read-only repo & Git harnesses**: Every contributor model runs in parallel inside a `bwrap` sandbox with its own session (no access to your terminal). The filesystem is read-only, and every home directory, `/root`, `/run` (Docker, snapd, D-Bus and systemd sockets; only the DNS stub comes back), `/var/log`, `/var/crash`, `/var/mail`, `/var/spool`, `/var/tmp`, `/var/snap`, `/srv`, `/media`, `/mnt` and the XDG dirs are hidden. Contributors read a **read-only snapshot** of the reviewed project, built once per run: tracked and untracked files minus git-ignored ones, secret-looking files and dirs (`.env*`, `.envrc`, keys, `credentials.json`, `.aws/`, ..., tracked or not, case-insensitive, nested repos and submodules included), credential dirs, `run_dir` and quorum's stage dirs. Edits or new files on the host during a run never reach them. Git works through a shadow git dir: copied refs and index, the real object store mounted read-only, and a generated config holding only repository-format keys (no remotes, credentials, diff drivers, pagers or hooks). A `.git` that points at another repository is refused, as are projects git cannot inspect or that hold more than 200,000 files or 2 GB. Running quorum from `$HOME`, `/`, `/home`, `/run`, `/tmp`, a credential dir or quorum's `history/` gives contributors an empty working dir. Each CLI gets a throwaway agent dir holding only its own credential (pi: the one provider entry from `auth.json`; codex: `auth.json` plus a few `config.toml` settings, so no MCP servers, plugins or hooks; claude: only the `claudeAiOauth` login, not MCP tokens). A refreshed OAuth token is copied back to your real credential file only if that file is unchanged and the token is for the same account. The environment is allowlisted (`QUORUM_SANDBOX_ENV_PASS=NAME,...` adds names; proxy URLs with credentials are dropped; `TMPDIR=/tmp`). The network stays shared, since contributors must reach their provider, which also leaves abstract Unix sockets such as X11's reachable. Inside bwrap codex runs with `-s danger-full-access`: its own sandbox cannot nest under Ubuntu's AppArmor userns restriction, so the outer bwrap is the boundary: codex gets an unrestricted shell (network, writable `/tmp`, its own OpenAI token) inside it, and its template's `-s read-only` only applies as written with `QUORUM_DISABLE_BWRAP=1`. pi and claude use strictly read-only file and Git inspection tools (`pi --tools read,grep,find,ls,git --extension git-readonly.ts`, `claude --safe-mode --tools Read,Grep,Glob,Bash --allowedTools ...`). A missing `bwrap` fails closed; `QUORUM_AUTO_INSTALL_BWRAP=1` opts into installing it, `QUORUM_DISABLE_BWRAP=1` runs unsandboxed.
3. **No voting or averaging**: Synthesis maps convergences and substantive divergences across 4 auditable layers (Convergences, Key Divergences, Opinionated Synthesizer Draft, and Verbatim citations). Crucially, **the synthesizer never contributes to the same run**.
4. **Empirical outcome ledger**: After real-world validation, human outcomes (`accepted`, `partial`, `rejected`, `later-wrong`) are recorded in `outcome.md` and appended to a local JSONL calibration ledger (`calibration/ledger.jsonl`).

## Architecture & Workflow

```text
  Question File ──► Pre-Launch Question Audit (question-audit.md)
                                │
                                ▼
             ┌──────────────────────────────────────┐
             │      Round 1: Blind Parallel Run     │
             │        (quorum.py run / quorum.sh)   │
             └──────────────────┬───────────────────┘
                                │
     ┌──────────┬──────────┬────┴─────┬──────────┬──────────┐
     ▼          ▼          ▼          ▼          ▼          ▼
  Gemini     Codex     Mistral      Opus     DeepSeek      GLM     (+ Kimi, Qwen,
 (4-argon) (6.1-sol)  (large-4)   (Claude)   (flash)   (zai-glm)    Grok, MiniMax)
     │          │          │          │          │          │
     └──────────┴──────────┴────┬─────┴──────────┴──────────┘
                                │
                                ▼
             raw/<label>.txt + statuses/<label>.status
                       + run.json manifest
                                │
                                ▼
             Clerical Concordance Scaffold (quorum.py judge)
                  + 4-Layer Human/Synthesizer Audit
                                │
                                ▼
             Post-Execution Evaluation (quorum.py eval)
                    ──► calibration/ledger.jsonl
```

## Default Contributor Lineup

Defined in [`models.yaml`](models.yaml) (all wrapped in the `bwrap` sandbox described above, with `GIT_OPTIONAL_LOCKS=0`):

| Label | Provider | Default Model | Fallback (Quota/Error) | Read-Only File & Git Harness (`tool_policy: repo_tools`) |
| :--- | :--- | :--- | :--- | :--- |
| `gemini` | `google` | `gemini-4-argon` | `gemini-3.8-flash` | `pi --tools read,grep,find,ls,git --extension git-readonly.ts` |
| `codex` | `openai-codex` | `gpt-6.1-sol` | — | `codex exec -s read-only` (rewritten to `-s danger-full-access` inside bwrap) |
| `mistral` | `mistral` | `mistral-large-4` | — | `pi --tools read,grep,find,ls,git --extension git-readonly.ts` |
| `opus` | `anthropic` | `opus` | — | `claude --safe-mode --tools Read,Grep,Glob,Bash --allowedTools "Bash(git ...)"` |
| `deepseek` | `deepseek` | `deepseek-flash` | — | `pi --tools read,grep,find,ls,git --extension git-readonly.ts` |
| `glm` | `mistral` | `zai-glm-latest` | — | `pi --tools read,grep,find,ls,git --extension git-readonly.ts` |
| `kimi` | `openrouter` | `moonshotai/kimi-k3.1-pro` | — | `pi --no-tools` (pay-per-token: no repo access) |
| `qwen` | `openrouter` | `qwen/qwen3.8-max-0902` | — | `pi --no-tools` (pay-per-token: no repo access) |
| `grok` | `openrouter` | `x-ai/grok-4.7` | — | `pi --no-tools` (pay-per-token: no repo access) |
| `minimax` | `openrouter` | `minimax/minimax-m3` | — | `pi --no-tools` (pay-per-token: no repo access) |

Additional model aliases available via `--models`: `openai`, `gpt-6.1-sol`, `gpt-6-sol`, `gpt-5.5`, `gemini-4-argon`, `gemini-3.8-flash`, `kimi-k3`, `mistral-large-4`, `mistral-large-latest`, `zai-glm-latest`, `zai-glm`.

> **Synthesizer ≠ Contributor Invariant**: When an agent (e.g., Claude Opus or Gemini) orchestrates Quorum and synthesizes the 4-layer report, it should exclude its own model family from the contributor lineup via `--models` (for example, `--models gemini,codex,mistral,deepseek,glm,kimi,qwen,grok,minimax` when Claude synthesizes) to prevent self-favoring bias.

## Installation

Requires Python 3.10+, `PyYAML`, and the underlying CLI runners configured in `models.yaml` (`pi`, `codex`, `claude`).

```bash
git clone https://github.com/citizenu03bb/quorum.git
cd quorum
python3 -m pip install pyyaml
```

To expose Quorum as an agent skill in Claude Code and Google Antigravity:

```bash
ln -s "$(pwd)" ~/.claude/skills/quorum
ln -s "$(pwd)" ~/.gemini/config/skills/quorum
```

### Installed release and data folder

`pip install` (not editable) packs only the code (`quorum.py`, `quorum_hostbroker.py`). The data stays in a folder of your choice, the **data folder**: `models.yaml`, `git-readonly.ts`, and the `history/` and `calibration/` outputs. Point the installed release at it with `QUORUM_HOME=DIR` or `quorum --home DIR run ...`; without either, quorum uses the folder holding `quorum.py`, so a repo checkout and `./quorum.sh` work as before.

```bash
QUORUM_HOME=~/Projects/quorum python3 -m quorum run /tmp/question.txt
```

The optional `hostbroker.plugins` entry point (`quorum_hostbroker`) runs `python -m quorum run` with the broker's own interpreter, so a pinned install runs the pinned code. Its `dir` option names the data folder only; new commits in that folder's checkout do not change the code that runs. They can still change `models.yaml` and `git-readonly.ts`.

## Usage

### 1. Run Round 1 (Blind Parallel Deliberation)

```bash
# Write the audited question
cat << 'EOF' > /tmp/question.txt
What are the trade-offs between rank-1 weight updates and null-space constrained multi-layer updates under 4-bit quantization?
Is there an implicit assumption in this framing that should be challenged?
EOF

# Run default contributor lineup (creates history/<run-id>/)
./quorum.sh /tmp/question.txt

# Or select specific models and an explicit output directory
./quorum.sh --models gemini,mistral,glm /tmp/question.txt /tmp/quorum-run

# Re-run into an existing output directory (requires --force to overwrite)
./quorum.sh --force --models gemini,mistral,glm /tmp/question.txt /tmp/quorum-run

# Or use the 'panel' profile to auto-generate the clerical concordance scaffold
./quorum.sh --profile panel /tmp/question.txt
```

Each run directory contains:
- `question.txt`: Exact prompt sent to all contributors
- `question-audit.md`: Pre-launch audit checklist
- `run.json`: Reproducible execution manifest (models, commands, exit codes, wall-clock latency)
- `raw/<label>.txt`: Unmodified model outputs
- `statuses/<label>.status`: Per-model exit status and elapsed time
- `outcome.md`: Template for post-hoc human evaluation

### 2. Generate Concordance & Synthesis Scaffolds

```bash
python3 quorum.py judge history/<run-id>
```

Produces `concordance.json` (verifying byte counts, citations, and exit codes without inventing claims) and `synthesis.md` structured into the 4 synthesis layers:
1. **Convergences** (~20s read). Each one states how many contributors agreed at blind round 1 and the equivalent number of independent votes (`n_eff = k / (1 + (k−1)·φ̄)`, with φ̄ = 0.4 until measured for the lineup), the cheapest test that could refute it, and whether it was verified or is only shared opinion. Unanimity is treated as a possible shared blind spot, not as certainty.
2. **Key Divergences** (who claims what, why they split, what is at stake)
3. **Draft Synthesis** (marked *draft, audit me*, with explicit epistemic confidence markers)
4. **Verbatim** (clickable/auditable citations to `raw/<label>.txt`)

### 3. Optional Round 2: Adversarial Debate (`cross-exam` or `mesh`)

After Round 1, compose per-model follow-up prompts (`<label>.prompt.txt`) in a round-2 directory and run:

```bash
./quorum-round.sh history/<run-id>/round2-crossexam
# Equivalent direct Python invocation:
python3 quorum.py round history/<run-id>/round2-crossexam
```

Two topologies are supported by prompt construction:
- **`cross-exam` (mediated, default)**: Each contributor receives only the anonymized counter-claim challenging its specific position, forcing independent re-derivation without framing absorption.
- **`mesh` (peer-addressable)**: Contributors receive full named peer responses. Maximizes coalition discovery and fine-grained forks, at the cost of higher framing contagion.

Set `QUORUM_BACKEND=coms-net` to route Round 2 through persistent `pi` nodes managed by `quorum-coms-net.sh` and `quorum-coms-net-up.sh` (retaining round-to-round reasoning state).

### 4. Record Empirical Outcome (`eval`)

Once a decision has been tested against reality, fill out `history/<run-id>/outcome.md` (`Status: accepted | partial | rejected | later-wrong`, `Assessed: YYYY-MM-DD`, `Key Contributor`, and section notes) and append it to the calibration ledger:

```bash
python3 quorum.py eval history/<run-id>
```

## Configuration & Environment Variables

| Variable | Description |
| :--- | :--- |
| `QUORUM_HOME` | Data folder (`models.yaml`, `git-readonly.ts`, `history/`, `calibration/`); default: the folder holding `quorum.py`. Same as `quorum --home DIR` |
| `QUORUM_MODELS_PATH` | Override path to `models.yaml` |
| `QUORUM_LEDGER_PATH` | Override destination path for `calibration/ledger.jsonl` |
| `QUORUM_MODEL_CMD_<label>` | Override command template for contributor `<label>` in `quorum.py` |
| `QUORUM_TEST_CMD_<label>` | Hermetic test command override for contributor `<label>` in `quorum.py` |
| `QUORUM_BACKEND` | Round-2 backend: `cli` (default stateless via `quorum.py round`) or `coms-net` (persistent nodes) |
| `QUORUM_CONTRIB_<label>` | Override `provider/model` mapping for `<label>` in `quorum-coms-net.sh` (hyphens normalized to `_`) |
| `QUORUM_SENDER_MODEL` | Ephemeral router model for `quorum-coms-net.sh` (default: `deepseek/deepseek-flash`) |
| `QUORUM_AWAIT_MS` | Reply timeout in milliseconds for `quorum-coms-net.sh` (default: `220000`) |

## Testing

The test suite is hermetic: it uses temporary directories and `QUORUM_TEST_CMD_<label>` overrides, never invoking external APIs or mutating `history/` or `calibration/`.

```bash
python3 -m unittest discover -s tests -v
```

## License

[MIT](LICENSE)
