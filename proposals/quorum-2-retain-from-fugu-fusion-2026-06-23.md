# Quorum 2 — Ideas to Retain from Fugu, OpenRouter Fusion, and Adjacent Systems

Status: proposal stash for later critique. Not current operating doctrine.
Date: 2026-06-23

## Context

This note captures ideas from comparing local Quorum with:

- Sakana Fugu / Fugu Ultra: a model-orchestration API that dynamically coordinates multiple models behind one endpoint.
- OpenRouter Fusion: a router/tool pattern where multiple models answer in parallel, a judge analyzes agreement/disagreement, and a final response is synthesized.
- Adjacent systems/papers/frameworks: Mixture-of-Agents, Self-MoA, tool-strategy diversity, LangGraph/AutoGen-style durable agent runtimes.

The intent is to make Quorum more versatile, generic, and performant without losing its current epistemic advantage: transparent dissent.

## Non-Negotiable Principle

Do not turn Quorum into a vote or an opaque answer machine.

Quorum's edge is not just "ask several models." Its edge is that the user can inspect raw disagreement, contamination, assumptions, and synthesis decisions.

Keep:

- Raw outputs.
- Verbatim traceability.
- No majority vote.
- Explicit divergence mapping.
- Human-auditable synthesis.
- Question-audit discipline.

## 1. Fusion-Style Judge Pass

Retain from OpenRouter Fusion: `panel -> judge -> final synthesis`.

OpenRouter Fusion's useful move is the structured judge layer. The judge compares panel responses for:

- consensus,
- contradictions,
- coverage gaps,
- unique insights,
- blind spots,
- confidence signals.

Quorum could add:

```text
quorum run q.txt
  -> raw/model outputs
  -> judge.json
  -> synthesis.md
```

Candidate `judge.json`:

```json
{
  "consensus": [],
  "material_disagreements": [],
  "unique_insights": [],
  "coverage_gaps": [],
  "unsupported_claims": [],
  "source_conflicts": [],
  "recommended_next_round": "none | cross-exam | mesh | verifier | tool-run"
}
```

Important: the judge should not replace human synthesis on high-stakes/high-entropy runs. It should reduce clerical load and make disagreements easier to audit.

## 2. Fugu-Style Adaptive Coordinator

Retain from Sakana Fugu: dynamic orchestration.

Useful idea: not "many models," but adaptive model selection, task decomposition, switching, and coordination through one interface.

Quorum version should be transparent:

```text
quorum plan q.txt
  -> task_type: architecture | code | research | factual | adversarial-review
  -> entropy: low | medium | high
  -> freshness_need: none | web | authoritative-sources-required
  -> risk: low | medium | high
  -> suggested_profile: quick | fusion | audit | code | research | deep
```

Planner output should remain visible and overrideable:

```text
models
topology
tool access
round limit
budget
judge model
whether human synthesis is required
```

Avoid copying Fugu's opacity. Quorum should be a transparent coordinator, not a black-box supermodel.

## 3. Profiles Instead of One Canonical Quorum

Current Quorum is specialized for high-entropy architecture/methodology questions. Make it generic through profiles:

```text
quick      1 strong model + optional verifier
fusion     3-5 model panel + structured judge
audit      current Quorum behavior, human-first synthesis
research   web/search/fetch enabled, citation judge
code       implementer + reviewer + test/verifier
deep       multi-round cross-exam/mesh with persistent coms-net
cheap      small/fast models first, escalate only on conflict
```

This makes Quorum usable for more tasks without forcing every task through the expensive "full epistemic panorama" path.

## 4. Model Pool Registry

Replace hard-coded `gemini/codex/deepseek` behavior with a registry:

```yaml
models:
  codex:
    provider: openai-codex
    model: gpt-5.5
    strengths: [code, patching, repo_reasoning]
    cost: high
    latency: medium
    tools: [filesystem]

  gemini:
    provider: google
    model: gemini-2.5-pro
    strengths: [long_context, synthesis, multimodal]
    cost: medium

  deepseek:
    provider: deepseek
    model: deepseek-v4-pro
    strengths: [reasoning, adversarial_review]
    cost: low
```

Profiles should select by capability and budget, not fixed names.

Avoid static role mythology like "Gemini = systemic" or "Codex = performance." Roles should be temporary, task-local, and empirically calibrated.

## 5. Self-MoA / Multi-Sampling Mode

Retain from Self-MoA findings: multiple samples from the strongest model can outperform heterogeneous model mixing on some tasks.

Quorum should support both:

```text
inter-model diversity:
  codex + gemini + deepseek

intra-model variance:
  codex x5, judge compares samples
```

Heuristic:

```text
Need frame diversity -> multiple models.
Need best answer quality on narrow task -> best model, multiple samples, verifier.
```

This is already hinted in current Quorum's "multi-sampling intra-modèle" note; make it a first-class profile later.

## 6. Tool-Strategy Diversity

Retain from tool-diversity systems: diversify methods, not only model identities.

Candidate lenses:

```text
no_tools        pure reasoning
web_first       current-source answer
code_first      executable/checkable answer
skeptic         challenge assumptions
verifier        look only for breakage
source_judge    inspect citation/source quality
```

This may be more valuable than simply adding a fourth or fifth generic model.

Example profile:

```text
research:
  - one no-tools reasoner to avoid search anchoring
  - one web-first researcher
  - one source skeptic
  - one judge that flags unsupported or stale claims
```

## 7. Early Stopping and Escalation

Do not always fire the full cannon.

Add escalation logic:

```text
quorum quick q.txt
  if high confidence and low disagreement -> stop
  if disagreement or low confidence -> judge
  if still unresolved -> cross-exam
  if high stakes -> human synthesis required
```

This improves cost, latency, and daily usability.

Candidate escalation triggers:

- model confidence low,
- judge detects material disagreement,
- source conflict,
- high-stakes tag,
- freshness required,
- implementation/test failure,
- user explicitly asks for deep audit.

## 8. Durable Graph Runtime

Retain from LangGraph/AutoGen-style systems:

- explicit state,
- resumability,
- checkpoints,
- human interrupts,
- traces,
- reusable workflows.

Quorum already writes output folders. Next step: a run manifest.

Candidate `run.json`:

```json
{
  "run_id": "",
  "question_hash": "",
  "created_at": "",
  "profile": "audit",
  "models": [],
  "topology": "blind_then_cross_exam",
  "tool_policy": {},
  "cost": {},
  "latency": {},
  "artifacts": {}
}
```

This enables resuming, comparing, evaluating, and building calibration over time.

## 9. Calibration Ledger

Most important long-term performance upgrade.

Every run should eventually record:

```text
what each model claimed
what the judge thought
what the user accepted
what later proved wrong
which model found the key insight
which topology helped
actual cost/latency
```

This lets Quorum learn local empirical routing instead of relying on model reputations or stale anecdotes.

Candidate files:

```text
history/<run-id>/run.json
history/<run-id>/judge.json
history/<run-id>/outcome.md
calibration/ledger.jsonl
```

## What Not to Copy

Do not copy Fugu's opacity. Quorum's advantage is inspectable disagreement.

Do not copy majority voting. Keep "map contradictions, do not average them."

Do not add more models by default. Add routing and judge structure first.

Do not use static roles by model. Assign temporary roles per run.

Do not let a judge collapse disagreement into false consensus.

## Concrete Quorum 2 CLI Shape

Possible future commands:

```text
quorum plan q.txt
quorum run q.txt --profile fusion
quorum judge /tmp/quorum-run
quorum synth /tmp/quorum-run
quorum round /tmp/quorum-run --topology cross-exam
quorum eval /tmp/quorum-run --outcome accepted|rejected|partial
```

## Suggested Build Order

1. Add model registry + profiles.
2. Add structured judge JSON.
3. Add planner/router.
4. Add tool-strategy agents.
5. Add cost/latency/run manifests.
6. Add calibration ledger.
7. Only then experiment with learned or heuristic Fugu-style coordination.

## Design Slogan

Make Quorum generic through routing, profiles, and structured judging.

Make Quorum performant through early stopping, model registry, and calibration.

Keep Quorum valuable by preserving transparent dissent.

## Harness vs Skill Boundary

Recommendation: Quorum should become a full agent harness, while the `quorum` skill remains the thin trigger/interface.

Do not stuff the harness into `SKILL.md`. The skill should say when to use Quorum, how to invoke it, and which reference/proposal files matter. The harness should own the machinery:

- model registry,
- planner,
- profiles,
- judge pass,
- manifests,
- transcripts,
- calibration ledger,
- retries,
- cost tracking,
- round orchestration.

Preferred shape:

```text
~/.claude/skills/quorum/
  SKILL.md                 thin usage doctrine
  proposals/               design notes
  references/              deeper operating docs
  scripts/ or harness/     actual runnable Quorum system
  history/                 run artifacts
  calibration/             outcomes/ledger
```

Practical next build:

1. Harness core: `quorum run`, `quorum judge`, `quorum synth`, `quorum round`.
2. Run manifest: `run.json` for model list, profile, topology, cost, latency, artifacts.
3. Profiles: `quick`, `fusion`, `audit`, `research`, `code`, `deep`.
4. Model registry: provider/model/cost/strength/tool policy.
5. Structured judge: Fusion-style `judge.json`.
6. Calibration ledger: accepted/rejected/later-wrong/later-useful.
7. Trace corpus: save good runs as future training/eval data.

## LoRA Adapter Angle

The claim that agent skills can be converted into LoRA adapters is real but research-stage. Relevant examples:

- Skill-to-LoRA: converts `SKILL.md`-style procedural skills into skill-specific LoRA adapters by generating skill-guided demonstrations.
- LatentSkill: moves textual skills into plug-and-play LoRA adapters to reduce prompt-token overhead and improve task behavior.

Do not design Quorum around LoRA as the primary path yet.

For Quorum, LoRA is not the core upgrade because Quorum's value is external, inspectable orchestration:

- multiple real models,
- raw artifacts,
- disagreement preservation,
- explicit judge/synthesis,
- durable transcripts,
- human audit,
- adaptive topology.

A LoRA can learn a behavioral tendency like "perform a question audit before answering" or "structure synthesis as convergence/divergence/draft/verbatim." It cannot cleanly replace shell orchestration, provider routing, coms-net, cost tracking, raw transcript storage, or multi-model disagreement.

The LoRA-aware move is not "train adapters now." It is: start collecting clean traces now. If Skill-to-LoRA-style tooling becomes practical locally, Quorum will already have the demonstrations needed to compile stable sub-behaviors into adapters later.

Conclusion: extend Quorum into a harness, keep the skill as the compact entrypoint and doctrine layer, and treat LoRA as a future compilation target for stable habits rather than a replacement for the harness.
