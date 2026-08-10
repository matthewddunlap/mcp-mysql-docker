#!/usr/bin/env bash
# =============================================================================
# deploy/ollmcp-run.sh
# -----------------------------------------------------------------------------
# Launches the interactive ollmcp TUI (pulled from GHCR) on llm.network, wired
# to Ollama and the mysql-mcp SSE endpoint via the mounted servers.json.
#
# Usage:
#   OWNER=your-gh-user ./ollmcp-run.sh
#   OWNER=your-gh-user MODEL=qwen3-coder:30b ./ollmcp-run.sh
# =============================================================================
set -euo pipefail

# --- Tunables (override via environment) ------------------------------------
OWNER="${OWNER:?Set OWNER to your GitHub org/user (lowercase), e.g. matthewddunlap}"
OLLMCP_TAG="${OLLMCP_TAG:-latest}"
MODEL="${MODEL:-qwen3-coder:30b}"
NETWORK="${NETWORK:-llm}"                              # Quadlet llm.network -> podman net "llm"
CONFIG_DIR="${CONFIG_DIR:-/srv/podman/config/ollmcp}" # holds servers.json + saved prefs

# ollmcp only talks to intra-network services, so ALL traffic must BYPASS squid.
NO_PROXY_VALUE="localhost,127.0.0.1,0.0.0.0,::1,ollama,openwebui,mysql-mcp,.priv.digitechcomputer.com,10.0.0.0/8"

sudo mkdir -p "${CONFIG_DIR}"

exec sudo podman run --rm -it \
  --name ollmcp \
  --network "${NETWORK}" \
  -e OLLAMA_HOST="http://ollama:11434" \
  -e no_proxy="${NO_PROXY_VALUE}" \
  -e NO_PROXY="${NO_PROXY_VALUE}" \
  -v "${CONFIG_DIR}:/home/mcp/.config/ollmcp:Z" \
  "ghcr.io/${OWNER}/ollmcp:${OLLMCP_TAG}" \
  ollmcp \
    --servers-json /home/mcp/.config/ollmcp/servers.json \
    --model "${MODEL}"
