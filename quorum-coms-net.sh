#!/usr/bin/env bash
# quorum-coms-net.sh — LIVE coms-net mesh driver for the quorum.
#
# Two topologies, both available (pick per question):
#   orchestrated : THIS script routes round prompts to persistent nodes and
#                  collects replies. Nodes stay up across rounds → round-to-round
#                  MEMORY (each keeps its round-1 reasoning). Controller above peers.
#   flat         : nodes are seeded to message EACH OTHER directly (peer-to-peer,
#                  no controller); the script only seeds + harvests finals. Emergent.
#
# Substrate: disler's Bun hub + persistent pi nodes in tmux + patched coms-net ext.
# Prereqs: hub up (quorum-coms-net-up.sh up), Node>=22, tmux, extension ported to
# @earendil-works scope.
#
# Commands:
#   up [name=provider/model ...]   launch persistent idle nodes (default: deepseek+gemini+mistral+glm)
#   list                           registered agents
#   down                           kill all qnode_* sessions
#   ask <target> <promptfile> [out]   send one message to a node, await + save reply (primitive)
#   orchestrated <qfile> [outdir]  fan-out qfile to every node, collect replies
#   flat <qfile> [outdir]          seed every node to debate peers directly, collect finals

set -u
EXT="${QUORUM_COMS_NET_EXT:-$HOME/Projects/pi-vs-claude-code/extensions/coms-net.ts}"
PROJECT="${PI_COMS_NET_PROJECT:-quorum}"   # must match quorum-coms-net-up.sh's default (quorum)
DISC="$HOME/.pi/coms-net/projects/$PROJECT/server.json"
SECRET="$HOME/.pi/coms-net/projects/$PROJECT/server.secret.json"
PREFIX="qnode_"
SESSION_ROOT="${QUORUM_COMS_NET_SESSIONS:-$HOME/.pi/coms-net/sessions}"  # per-node session dirs (readable transcripts)
XSCRIPT="$(dirname "$0")/qcn-transcript.py"
SENDER_MODEL="${QUORUM_SENDER_MODEL:-deepseek/deepseek-flash}"   # cheap ephemeral router
AWAIT_MS="${QUORUM_AWAIT_MS:-220000}"
DEFAULT_NODES=( "deepseek=deepseek/deepseek-flash" "gemini=google/gemini-4-argon" "mistral=mistral/mistral-large-4" "glm=mistral/zai-glm-latest" "kimi=openrouter/moonshotai/kimi-k3.1-pro" "qwen=openrouter/qwen/qwen3.8-max-prime" "grok=openrouter/x-ai/grok-4.7" "minimax=openrouter/minimax/minimax-m3" )

# Canonical contributor → provider/model lineup (mirrors round-1 models.yaml default lineup).
# Used by `round` to map a <label>.prompt.txt to the node it should run on.
# Override a single label via env, e.g. QUORUM_CONTRIB_codex=openai-codex/gpt-5.5
# Hyphens in <label> are normalized to underscores in the env var name
# (e.g. QUORUM_CONTRIB_mistral_large_4 or QUORUM_CONTRIB_zai_glm_latest).
contributor_spec(){
  local safe_label="${1//[^A-Za-z0-9_]/_}"
  local var="QUORUM_CONTRIB_${safe_label}"
  local v="${!var:-}"
  [[ -n "$v" ]] && { echo "$v"; return; }
  case "$1" in
    gemini|gemini-4-argon) echo "google/gemini-4-argon" ;;
    gemini-3.8-flash)      echo "google/gemini-3.8-flash" ;;
    codex|openai|gpt-6.1-sol) echo "openai-codex/gpt-6.1-sol" ;;
    gpt-6-sol)             echo "openai-codex/gpt-6-sol" ;;
    gpt-5.5)               echo "openai-codex/gpt-5.5" ;;
    deepseek) echo "deepseek/deepseek-flash" ;;
    mistral|mistral-large-4) echo "mistral/mistral-large-4" ;;
    mistral-large-latest)   echo "mistral/mistral-large-latest" ;;
    zai-glm|zai-glm-latest|glm) echo "mistral/zai-glm-latest" ;;
    kimi)     echo "openrouter/moonshotai/kimi-k3.1-pro" ;;
    kimi-k3)  echo "openrouter/moonshotai/kimi-k3" ;;
    qwen)     echo "openrouter/qwen/qwen3.8-max-prime" ;;
    grok)     echo "openrouter/x-ai/grok-4.7" ;;
    minimax)  echo "openrouter/minimax/minimax-m3" ;;
    *)        echo "" ;;
  esac
}

hub_url(){
  [[ -f "$DISC" ]] || return 0
  local u
  u="$(grep -oE '"local_url"[^,}]*' "$DISC" 2>/dev/null | grep -oE 'https?://[^"]+' | head -1)"
  [[ -n "$u" ]] && { echo "$u"; return 0; }
  grep -oE 'https?://[0-9.]+:[0-9]+' "$DISC" 2>/dev/null | head -1
}
hub_tok(){ grep -oE '"token"[[:space:]]*:[[:space:]]*"[^"]+"' "$SECRET" 2>/dev/null | grep -oE '[A-Za-z0-9_.-]{12,}' | tail -1; }
node_names(){ curl -fsS -H "Authorization: Bearer $(hub_tok)" "$(hub_url)/v1/agents?project=$PROJECT" 2>/dev/null \
  | python3 -c 'import sys,json;[print(a["name"]) for a in json.load(sys.stdin)["agents"] if a["name"]!="orchestrator"]'; }

# Resolve a registered node name by its model (nodes register under auto-IDs, NOT
# their launch label — pi-core swallows --name before the coms-net ext sees it,
# so model is the reliable join key; each contributor has a distinct provider/model).
resolve_by_model(){ # provider/model-or-bare-model -> registered name (first match)
  curl -fsS -H "Authorization: Bearer $(hub_tok)" "$(hub_url)/v1/agents?project=$PROJECT" 2>/dev/null \
  | python3 -c 'import sys,json
key=sys.argv[1].split("/")[-1]
for a in json.load(sys.stdin).get("agents",[]):
  m=a.get("model","")
  if m==key or m.endswith(key): print(a["name"]); break' "$1"
}

# Ensure a persistent node exists for a contributor label; print its registered name.
ensure_node(){ # label
  local label="$1" spec prov model name
  spec="$(contributor_spec "$label")"; [[ -z "$spec" ]] && return 1
  prov="${spec%%/*}"; model="${spec#*/}"
  name="$(resolve_by_model "$model")"
  if [[ -z "$name" ]]; then
    launch_node "$label" "$prov" "$model" >&2
    local _; for _ in $(seq 1 40); do sleep 1; name="$(resolve_by_model "$model")"; [[ -n "$name" ]] && break; done
  fi
  [[ -n "$name" ]] && { echo "$name"; return 0; } || return 1
}

launch_node(){ # name provider model [seed]
  local name="$1" prov="$2" model="$3" seed="${4:-}"
  local sdir="$SESSION_ROOT/$name"; mkdir -p "$sdir"
  local git_ext
  git_ext="$(cd "$(dirname "$0")" && pwd -P)/git-readonly.ts"
  tmux kill-session -t "${PREFIX}${name}" 2>/dev/null
  # --no-extensions: load ONLY coms-net + git-readonly (-e still works). Without it, pi auto-loads
  # any globally installed router extension (which may hook before_agent_start +
  # pi.setModel() and silently reroute turns), destroying per-node model identity.
  # Keep nodes pure to their declared --provider/--model and read-only repo tools.
  tmux new-session -d -s "${PREFIX}${name}" \
    "GIT_OPTIONAL_LOCKS=0 GIT_PAGER=cat pi --no-extensions --no-mcp --no-skills --no-context-files --tools read,grep,find,ls,git -e '$EXT' -e '$git_ext' --provider '$prov' --model '$model' --name '$name' --project '$PROJECT' --session-dir '$sdir' ${seed:+\"$seed\"}; echo '<<EXIT rc='\$?'>>'; sleep 86400"
}

dump_transcript(){ # name [outfile]
  local name="$1" out="${2:-}" sf
  sf="$(find "$SESSION_ROOT/$name" -maxdepth 1 -type f -name '*.jsonl' -printf '%T@ %p\n' 2>/dev/null | sort -nr | head -1 | cut -d' ' -f2-)"
  [[ -z "$sf" ]] && { echo "no session for node '$name' (launched without per-node --session-dir?)"; return 1; }
  if [[ -n "$out" ]]; then python3 "$XSCRIPT" "$sf" >"$out" 2>/dev/null; echo "  transcript → $out"
  else echo "=== transcript: $name ($sf) ==="; python3 "$XSCRIPT" "$sf"; fi
}

send_and_await(){ # target promptfile outfile
  local target="$1" pf="$2" out="$3" prov="${SENDER_MODEL%%/*}" model="${SENDER_MODEL#*/}"
  local instr; instr="Use coms_net_send to deliver the message below VERBATIM to the agent named '$target'. coms_net_send returns a msg_id; then call coms_net_await with that msg_id and timeout_ms $AWAIT_MS. Print ONLY the reply text you receive, with no preamble.

=== MESSAGE TO $target ===
$(cat "$pf")"
  timeout $(( AWAIT_MS/1000 + 60 )) pi --print --no-extensions -e "$EXT" --provider "$prov" --model "$model" \
    --name "sender_$$_${target}" --project "$PROJECT" "$instr" > "$out" 2>"$out.err"
}

case "${1:-}" in
  up)
    shift; specs=( "$@" ); [[ ${#specs[@]} -eq 0 ]] && specs=( "${DEFAULT_NODES[@]}" )
    for s in "${specs[@]}"; do n="${s%%=*}"; pm="${s#*=}"; launch_node "$n" "${pm%%/*}" "${pm#*/}"; echo "launched $n (${pm})"; done
    echo "waiting for registration..."; sleep 12; "$0" list ;;
  list)
    curl -fsS -H "Authorization: Bearer $(hub_tok)" "$(hub_url)/v1/agents?project=$PROJECT" 2>/dev/null \
      | python3 -c 'import sys,json
d=json.load(sys.stdin)["agents"]
print(str(len(d))+" agent(s):")
[print("  "+a["name"].ljust(14)+a["model"].ljust(24)+a["status"]) for a in d]' 2>/dev/null || echo "hub unreachable" ;;
  down)
    for s in $(tmux ls 2>/dev/null | grep "^${PREFIX}" | cut -d: -f1); do tmux kill-session -t "$s" && echo "killed $s"; done ;;
  ask)
    send_and_await "$2" "$3" "${4:-/tmp/qcn-ask.txt}"; echo "--- reply ($2) ---"; cat "${4:-/tmp/qcn-ask.txt}" ;;
  orchestrated)
    qf="$2"; out="${3:-/tmp/qcn-orch-$(date +%s)}"; mkdir -p "$out"; cp "$qf" "$out/question.txt"
    for n in $(node_names); do echo "→ orchestrated send to $n"; send_and_await "$n" "$qf" "$out/$n.txt"; echo "  saved $out/$n.txt"; dump_transcript "$n" "$out/$n.transcript.txt"; done
    echo "outputs: $out" ;;
  flat)
    qf="$2"; out="${3:-/tmp/qcn-flat-$(date +%s)}"; mkdir -p "$out"; cp "$qf" "$out/question.txt"
    for n in $(node_names); do
      others="$(node_names | grep -vx "$n" | paste -sd, -)"
      pf="$out/.seed_$n.txt"
      { echo "You are node '$n' on a FLAT peer debate net. Peers you may address directly via coms_net_send: $others. No orchestrator — talk to peers directly."
        echo "Debate this question. Send your view to peers, coms_net_await their replies, push back where you disagree, then state your FINAL position."; echo; echo "QUESTION:"; cat "$qf"; } > "$pf"
      echo "→ seeding flat node $n (peers: $others)"; send_and_await "$n" "$pf" "$out/$n.final.txt"
    done
    for n in $(node_names); do dump_transcript "$n" "$out/$n.transcript.txt"; done
    echo "flat finals + full transcripts: $out" ;;
  round)
    # Round-2 debate backend: SAME prompt-file contract as quorum-round.sh
    # (<label>.prompt.txt, label in gemini|codex|deepseek|mistral) but routed to PERSISTENT
    # coms-net nodes → round-to-round memory (each node keeps its round-1 reasoning
    # across successive `round` calls). Topology lives in how the synthesiser composed
    # the prompts (cross-exam vs mesh), exactly as in quorum-round.sh. Nodes are left
    # UP afterwards; call `down` to stop them.
    rd="$2"; [[ -d "$rd" ]] || { echo "ERROR: no such dir: $rd" >&2; exit 1; }
    url="$(hub_url)"; { [[ -n "$url" ]] && curl -fsS "$url/health" >/dev/null 2>&1; } \
      || { echo "ERROR: hub not up — run quorum-coms-net-up.sh up first" >&2; exit 1; }
    shopt -s nullglob; pfs=( "$rd"/*.prompt.txt ); shopt -u nullglob
    [[ ${#pfs[@]} -eq 0 ]] && { echo "ERROR: no *.prompt.txt in $rd" >&2; exit 1; }
    echo "Round dir: $rd   backend: coms-net (persistent nodes, round-to-round memory)"
    for pf in "${pfs[@]}"; do
      label="$(basename "$pf" .prompt.txt)"
      spec="$(contributor_spec "$label")"
      [[ -z "$spec" ]] && { echo "skip '$label': no provider/model mapping (set QUORUM_CONTRIB_$label)" >&2; continue; }
      echo "→ ensuring node for $label ($spec)…"
      node="$(ensure_node "$label")" \
        || { echo "$label FAILED (node did not register)" > "$rd/.$label.status"; echo "  $label: node failed to come up" >&2; continue; }
      echo "→ round send: $label → node $node"
      t0=$(date +%s); send_and_await "$node" "$pf" "$rd/$label.txt"; rc=$?; t1=$(date +%s)
      echo "$label done: rc=$rc elapsed=$((t1-t0))s node=$node" > "$rd/.$label.status"
      dump_transcript "$label" "$rd/$label.transcript.txt" 2>/dev/null || true
    done
    echo "--- coms-net round complete (nodes left UP; '$0 down' to stop)"
    cat "$rd"/.*.status 2>/dev/null
    echo "Outputs:"; find "$rd" -maxdepth 1 -type f -name '*.txt' ! -name '*.prompt.txt' -printf '%s %p\n' 2>/dev/null ;;
  transcript)
    if [[ -n "${2:-}" ]]; then dump_transcript "$2"
    else for n in $(node_names); do echo; dump_transcript "$n"; done; fi ;;
  *) echo "usage: $0 {up [specs]|list|down|ask <t> <pf> [out]|orchestrated <qf> [out]|flat <qf> [out]|round <round_dir>|transcript [node]}" >&2; exit 1 ;;
esac
