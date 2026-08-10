#!/usr/bin/env bash
# =============================================================================
# mysql-mcp/entrypoint.sh
# -----------------------------------------------------------------------------
# Thin launcher for the MySQL MCP server in SSE/HTTP mode:
#   1. Fail fast with a clear message if required DB env vars are missing.
#   2. Auto-derive MCP_SSE_ALLOWED_HOSTS so the server accepts the Host header
#      the ollmcp client sends when connecting by container name (FastMCP
#      validates Host; a mismatch silently rejects every request).
#   3. Exec the server as PID 1 for clean signal handling / shutdown.
# =============================================================================
set -euo pipefail

# --- 1. Validate required connection settings (supplied at runtime) ----------
: "${MYSQL_HOST:?MYSQL_HOST is required (e.g. 10.x.x.x or db.internal)}"
: "${MYSQL_USER:?MYSQL_USER is required (use a READ-ONLY account for safety)}"
: "${MYSQL_PASSWORD:?MYSQL_PASSWORD is required}"
# MYSQL_DATABASE optional: omit for multi-database mode.
# MYSQL_PORT   optional: defaults to 3306 when unset.

# --- 2. Transport / bind defaults (guard; image already sets these) ----------
export MCP_TRANSPORT="${MCP_TRANSPORT:-sse}"
export MCP_SSE_HOST="${MCP_SSE_HOST:-0.0.0.0}"
export PORT="${PORT:-8000}"

# --- 2a. Auto-allow the Host headers a same-network client will send ---------
if [[ -z "${MCP_SSE_ALLOWED_HOSTS:-}" ]]; then
  _self_name="$(hostname)"   # e.g. "mysql-mcp" on llm.network
  export MCP_SSE_ALLOWED_HOSTS="${_self_name}:${PORT},localhost:${PORT},127.0.0.1:${PORT}"
fi

# --- 3. Informational banner (no secrets) ------------------------------------
echo "[mysql-mcp] starting SSE server"
echo "[mysql-mcp]   bind        : ${MCP_SSE_HOST}:${PORT}"
echo "[mysql-mcp]   db host     : ${MYSQL_HOST}:${MYSQL_PORT:-3306}"
echo "[mysql-mcp]   db user     : ${MYSQL_USER}"
echo "[mysql-mcp]   database    : ${MYSQL_DATABASE:-<multi-database mode>}"
echo "[mysql-mcp]   allowed host: ${MCP_SSE_ALLOWED_HOSTS}"

# --- 4. Hand off to the server as PID 1 --------------------------------------
exec mysql_mcp_server
