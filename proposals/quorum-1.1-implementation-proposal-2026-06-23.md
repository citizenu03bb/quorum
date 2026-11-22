# Quorum 1.1 — Implementation Proposal from Quorum Critique

Status: reconciled proposal for evaluation, not accepted doctrine.
Date: 2026-06-23

## Summary

The quorum critique rejects a large immediate "Quorum 2" jump. The shared direction is a smaller Quorum 1.1: preserve the current epistemic behavior, but make every run easier to inspect, resume, compare, and evaluate.

The next build should not add an adaptive planner, early stopping, or a synthesizing judge. It should first add durable, human-auditable state around the existing workflow.

Core principle:

```text
Improve auditability before adding intelligence.
```

## Reconciled Direction

Quorum remains specialized for high-entropy architecture, methodology, and strategic questions where disagreement is the product. It should not become a generic answer router for factual lookups, routine code tasks, or low-entropy questions.

The implementation direction is:

1. Keep `SKILL.md` as doctrine and invocation guidance.
2. Move execution mechanics into a harness over time.
3. Standardize run artifacts before adding new model-mediated judgment layers.
4. Record human outcomes before building routing heuristics.
5. Treat any future judge as a concordance over raw outputs, not an authority.

## Non-Goals

Do not build these in the first slice:

- Fugu-style adaptive coordinator.
- Automatic model/topology planner.
- Early stopping based on model confidence.
- Majority vote or confidence aggregation.
- Judge-generated final synthesis.
- Large profile matrix (`quick`, `cheap`, `code`, `research`, `deep`) before the core is observable.
- LoRA or adapter training machinery.

These ideas remain possible later, but only after the basic run and outcome data exists.

## Boundary

### `SKILL.md`

`SKILL.md` is not just a thin wrapper. It is the doctrine layer.

It should contain:

- When to use Quorum.
- When not to use Quorum.
- Mandatory question-audit rules.
- Non-negotiables: raw outputs, no voting, no static model roles, human-auditable synthesis.
- Synthesis format.
- Round-2 topology guidance.
- High-level invocation commands.
- References to proposals and deeper docs, clearly marked as doctrine or non-doctrine.

It should not contain:

- Provider command details.
- Model registry data.
- Profile implementation.
- Manifest schema details beyond user-facing basics.
- Harness internals.

### Harness

The harness owns machinery:

- Model invocation.
- Model registry/config.
- Run directory creation.
- `run.json` generation.
- Round orchestration.
- Transcript extraction.
- Outcome files.
- Calibration ledger aggregation.
- Future judge/concordance generation.
- Cost and latency bookkeeping.

Harness behavior that changes epistemic policy must be documented in `SKILL.md` or a referenced doctrine file.

## Proposed Run Layout

Every Quorum run should have a stable directory shape:

```text
history/<run-id>/
  question.txt
  question-audit.md
  run.json
  raw/
    gemini.txt
    codex.txt
    deepseek.txt
  statuses/
    gemini.status
    codex.status
    deepseek.status
  synthesis.md
  outcome.md
  rounds/
```

For compatibility with the current script, a first implementation may still write `gemini.txt`, `codex.txt`, and `deepseek.txt` at the run root, but the target shape should separate raw outputs and metadata.

## `run.json`

The manifest is the first high-leverage artifact. It records what happened without changing Quorum's epistemic behavior.

Minimum schema:

```json
{
  "run_id": "20260623-091234-slug",
  "created_at": "2026-06-23T09:12:34+02:00",
  "question_hash": "sha256:...",
  "profile": "audit",
  "topology": "blind",
  "question_file": "question.txt",
  "question_audit_file": "question-audit.md",
  "models": [
    {
      "label": "gemini",
      "provider": "google",
      "model": "gemini-2.5-pro",
      "command": ["agy", "--print-timeout", "10m", "-p", "..."],
      "output": "raw/gemini.txt",
      "status": "statuses/gemini.status",
      "exit_code": 0,
      "elapsed_seconds": 108
    }
  ],
  "artifacts": {
    "synthesis": "synthesis.md",
    "outcome": "outcome.md",
    "rounds": "rounds/"
  }
}
```

The manifest should include exact commands or enough structured command data to reproduce what ran. It should avoid hiding model selection behind labels alone.

## `outcome.md`

Per-run outcome should come before a global calibration ledger. It gives the user a low-friction place to record what proved useful.

Suggested template:

```markdown
# Outcome

Status: accepted | partial | rejected | later-wrong | pending
Assessed: YYYY-MM-DD

## What Was Useful

## What Was Wrong Or Misleading

## Key Insight

## Contributor Notes

- gemini:
- codex:
- deepseek:

## Follow-Up
```

## Calibration Ledger

After `outcome.md` exists and is used, add:

```text
calibration/ledger.jsonl
```

Each entry should be derived from a human-written outcome, not from judge confidence.

Minimum entry:

```json
{
  "run_id": "20260623-091234-slug",
  "assessed_at": "2026-06-23",
  "status": "partial",
  "key_contributor": "deepseek",
  "topology": "blind",
  "notes": "Found the important hidden premise; planner idea deferred."
}
```

The ledger is for later empirical routing, not immediate automation.

## Model Registry

A registry is useful, but it should not smuggle model-role mythology.

Acceptable fields:

```yaml
models:
  gemini:
    provider: google
    model: gemini-2.5-pro
    command_template: ["agy", "--print-timeout", "10m", "-p", "{prompt}"]
    cost_tier: medium
    tool_policy: no_tools

  codex:
    provider: openai-codex
    model: gpt-5.5
    command_template: ["codex", "exec", "--skip-git-repo-check", "{prompt}"]
    cost_tier: high
    tool_policy: repo_tools

  deepseek:
    provider: deepseek
    model: deepseek-v4-pro
    command_template: ["pi", "--print", "--provider", "deepseek", "--model", "deepseek-v4-pro", "--no-tools", "--no-skills", "--no-context-files", "{prompt}"]
    cost_tier: low
    tool_policy: no_tools
```

Avoid static `strengths: [systemic, adversarial, synthesis]` until backed by the calibration ledger. If capability notes are needed, mark them as uncalibrated.

## Profiles

Do not start with a profile matrix.

Initial profile:

- `audit`: current Quorum behavior. Blind parallel contributors, raw outputs, human synthesis.

Possible later profile:

- `panel`: raw multi-model panel plus optional concordance, no final synthesis.

Deferred profiles:

- `quick`
- `cheap`
- `code`
- `research`
- `deep`

The danger is not profiles themselves; it is hidden behavior. Every profile must expand into visible settings in `run.json`.

## Judge / Concordance

A future judge should be framed as a clerical concordance pass, not a decision-maker.

Allowed:

- Extract candidate agreements.
- Extract material disagreements.
- Extract unique claims.
- Flag unsupported claims.
- Quote or point to raw output locations.
- Propose questions for the human synthesizer.

Not allowed:

- Decide the final answer.
- Collapse disagreement into a confidence score.
- Gate early stopping.
- Replace reading raw outputs.

Safer schema direction:

```json
{
  "agreement_candidates": [
    {
      "claim": "...",
      "sources": ["codex:raw/codex.txt#section-3", "deepseek:raw/deepseek.txt#section-2"],
      "verbatim": ["...", "..."]
    }
  ],
  "material_disagreements": [
    {
      "issue": "...",
      "positions": [
        {"source": "codex", "claim": "...", "verbatim": "..."},
        {"source": "deepseek", "claim": "...", "verbatim": "..."}
      ],
      "question_for_synthesizer": "..."
    }
  ],
  "unsupported_claims": [],
  "possible_next_rounds": []
}
```

Prefer `possible_next_rounds` over `recommended_next_round` to avoid automation pressure.

## Build Order

### Phase 1 — Baseline Harness State

Goal: make current behavior durable without changing it.

Deliverables:

1. Initialize stable CLI entry point, preserving current `quorum.sh` compatibility.
2. Generate stable run directories.
3. Write `run.json`.
4. Write `question-audit.md` template or capture supplied audit text.
5. Write `outcome.md` template.
6. Keep raw model outputs inspectable.

Acceptance criteria:

- Existing blind three-model run still works.
- Exact model commands, outputs, statuses, and elapsed times are recorded.
- A failed contributor is represented cleanly in `run.json`.
- No judge, planner, profile routing, or early stopping exists.

### Phase 2 — Registry

Goal: remove hardcoded model commands without adding routing intelligence.

Deliverables:

1. Add `models.yaml`.
2. Have `quorum.sh` or new harness read labels from config.
3. Write expanded model selection into `run.json`.
4. Support explicit override by label/env, but no auto-selection.

Acceptance criteria:

- Same default lineup as current Quorum.
- Changing a model command does not require editing runner code.
- `run.json` records the fully expanded command/model data.

### Phase 3 — Outcomes and Ledger

Goal: start local empirical calibration.

Deliverables:

1. `quorum eval <run-dir>` helper or simple documented manual edit path.
2. Append-only `calibration/ledger.jsonl`.
3. Ledger entries derived from human outcome data.

Acceptance criteria:

- Outcome recording is easy enough to do after real runs.
- Ledger never imports judge confidence as truth.
- Ledger can be regenerated from `outcome.md` files if needed.

### Phase 4 — Concordance

Goal: reduce clerical load without replacing synthesis.

Deliverables:

1. `quorum judge <run-dir>` creates `concordance.json`.
2. Concordance entries cite raw outputs.
3. `synthesis.md` scaffold links to raw outputs and concordance.

Acceptance criteria:

- Human can audit every concordance claim against raw text.
- The judge produces no final answer.
- Raw outputs remain first-class.

### Phase 5 — Limited Profiles

Goal: expose manual modes only after artifacts are observable.

Deliverables:

1. Add `audit`.
2. Optionally add `panel`.
3. Expand profile settings into `run.json`.

Acceptance criteria:

- No planner chooses a profile.
- Profile behavior is explicit and inspectable.
- `audit` remains the default and preserves current doctrine.

## Open Decisions

1. Should `history/` live inside the skill repo, or should runtime histories move to `~/.local/share/quorum` or similar?
2. Should run IDs be timestamp-only, timestamp plus slug, or hash-based?
3. Should `question-audit.md` be mandatory as a file, or can it be embedded in `run.json`?
4. Should the first harness be Bash with small helpers, or Python for JSON/YAML correctness?
5. Should `quorum.sh` be updated immediately from stale `gemini` to `agy`, independent of the harness work?
6. Should `SKILL.md` remain the only doctrine doc, or should longer doctrine move to `references/doctrine.md`?

## Recommended First Patch

Build the smallest non-opaque slice:

```text
quorum.sh <question_file> [output_dir]
  -> same default contributors as today
  -> writes question.txt
  -> writes raw outputs
  -> writes statuses
  -> writes run.json
  -> writes outcome.md template
```

Do not add `judge`, `planner`, `profiles`, or `ledger` in this patch.

This creates a recovery point and evaluation substrate. The next proposal can then be judged against actual run artifacts instead of architecture sketches.
