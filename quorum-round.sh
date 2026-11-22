#!/usr/bin/env bash
# quorum-round.sh — run a follow-up debate round of an existing quorum.
#
# Usage: quorum-round.sh <round_dir>
#   <round_dir> must contain one <name>.prompt.txt per contributor
#   (name in models.yaml: gemini | codex | deepseek | mistral | glm | opus ...).
#   Writes <name>.txt + .<name>.status.
#
# This runner is TOPOLOGY-AGNOSTIC. The debate topology lives entirely in how
# the synthesiser composed each <name>.prompt.txt:
#   - blind      : (round 1 only — use quorum.sh, not this script)
#   - cross-exam : prompt = anonymised, claim-only challenge to THAT agent;
#                  peers never see each other's reasoning. Diversity-preserving.
#   - mesh       : prompt = full round-1 answers of the OTHER agents, named;
#                  agent may address peers directly (@nom). Peer-addressable.
#
# BACKEND = one-shot CLI re-invocation (no persistent process; no round-to-round
# memory — each agent relit le contexte à froid). Delegates to `quorum.py round`
# so Round 2 uses the exact same `models.yaml` registry and isolation rules as Round 1.
#   → Set QUORUM_BACKEND=coms-net to route the SAME <name>.prompt.txt files to
#     persistent `pi --provider` agents on the coms-net hub (round-to-round memory).

set -euo pipefail
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
ROUND_DIR="${1:?usage: quorum-round.sh <round_dir>}"
[[ -d "$ROUND_DIR" ]] || { echo "ERROR: no such dir: $ROUND_DIR" >&2; exit 1; }

BACKEND="${QUORUM_BACKEND:-cli}"
if [[ "$BACKEND" == "coms-net" ]]; then
    "$SCRIPT_DIR/quorum-coms-net-up.sh" up || { echo "ERROR: coms-net hub bring-up failed" >&2; exit 1; }
    exec "$SCRIPT_DIR/quorum-coms-net.sh" round "$ROUND_DIR"
fi

exec python3 "$SCRIPT_DIR/quorum.py" round "$ROUND_DIR"
