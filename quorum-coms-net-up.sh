#!/usr/bin/env bash
# quorum-coms-net-up.sh — bring up disler's coms-net hub for the quorum mesh backend.
#
# RUNS EXTERNAL CODE (disler/pi-vs-claude-code: a Bun HTTP/SSE hub + a pi extension).
# Review the repo before running. Loopback-only, ephemeral port, token written 0600.
#
# Usage:
#   quorum-coms-net-up.sh up      # clone (if needed) + launch hub + health check
#   quorum-coms-net-up.sh status  # show hub reachability + registered agents
#   quorum-coms-net-up.sh down    # stop hub (removes server.json/secret on SIGTERM)
#
# After `up`, launch one persistent pi agent per contributor (each auto-registers
# via the coms-net extension's init); they then talk via coms_net_send/await:
#   pi --provider google   -e "$EXT" --project quorum   # gemini node
#   pi --provider openai   -e "$EXT" --project quorum   # gpt/codex node
#   pi --provider deepseek -e "$EXT" --project quorum   # deepseek node
#   pi --provider mistral  -e "$EXT" --project quorum   # (optional 4th)

set -u
REPO_DIR="${QUORUM_COMS_NET_REPO:-$HOME/Projects/pi-vs-claude-code}"
SERVER="$REPO_DIR/scripts/coms-net-server.ts"
EXT="$REPO_DIR/extensions/coms-net.ts"
PROJECT="${PI_COMS_NET_PROJECT:-quorum}"
DISCOVERY="$HOME/.pi/coms-net/projects/$PROJECT/server.json"
LOG="${QUORUM_COMS_NET_LOG:-/tmp/coms-net-hub.$PROJECT.log}"

ensure_repo() {
    if [[ ! -f "$SERVER" ]]; then
        echo "Cloning disler/pi-vs-claude-code -> $REPO_DIR"
        git clone --depth 1 https://github.com/disler/pi-vs-claude-code "$REPO_DIR" || exit 1
    fi
}

hub_url() { [[ -f "$DISCOVERY" ]] && grep -oE '"local_url"[^,}]*' "$DISCOVERY" | grep -oE 'https?://[^"]+'; }

case "${1:-up}" in
    up)
        ensure_repo
        if url="$(hub_url)" && [[ -n "$url" ]] && curl -fsS "$url/health" >/dev/null 2>&1; then
            echo "Hub already up at $url"; exit 0
        fi
        echo "Launching hub (loopback, ephemeral port) — logs: $LOG"
        PI_COMS_NET_PROJECT="$PROJECT" PI_COMS_NET_LOG_QUIET=1 \
            setsid bun "$SERVER" > "$LOG" 2>&1 < /dev/null &
        for _ in $(seq 1 20); do
            sleep 0.5
            url="$(hub_url)" && [[ -n "$url" ]] && curl -fsS "$url/health" >/dev/null 2>&1 && break
        done
        url="$(hub_url)"
        if [[ -n "$url" ]] && curl -fsS "$url/health" >/dev/null 2>&1; then
            echo "Hub up: $url   (discovery: $DISCOVERY)"
            echo "Extension for pi agents: $EXT"
        else
            echo "Hub failed to come up — see $LOG" >&2; tail -10 "$LOG" >&2; exit 1
        fi
        ;;
    status)
        url="$(hub_url)"; [[ -z "$url" ]] && { echo "no discovery file at $DISCOVERY"; exit 1; }
        echo "hub: $url"; curl -fsS "$url/health" 2>/dev/null && echo
        tok="$(grep -oE '"token"[^,}]*' "$HOME/.pi/coms-net/projects/$PROJECT/server.secret.json" 2>/dev/null | grep -oE '[A-Za-z0-9_-]{8,}')"
        [[ -n "$tok" ]] && curl -fsS -H "Authorization: Bearer $tok" "$url/v1/agents" 2>/dev/null && echo
        ;;
    down)
        pkill -f "coms-net-server.ts" && echo "hub stopped" || echo "no hub process found"
        ;;
    *) echo "usage: $0 {up|status|down}" >&2; exit 1 ;;
esac
