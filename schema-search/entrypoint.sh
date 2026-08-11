#!/usr/bin/env bash
# =============================================================================
# schema-search/entrypoint.sh
# -----------------------------------------------------------------------------
# Validates required DB env, sets SSE defaults, then execs the server as PID 1.
# Mirrors the mysql-mcp entrypoint so operational behavior is consistent.
# =============================================================================
set -euo pipefail

# Required connection settings (supplied at runtime from the Quadlet env file).
: "${MYSQL_HOST:?MYSQL_HOST is required}"
: "${MYSQL_USER:?MYSQL_USER is required (read-only account)}"
: "${MYSQL_PASSWORD:?MYSQL_PASSWORD is required}"
: "${MYSQL_DATABASE:?MYSQL_DATABASE is required (the schema to index, e.g. IMXTripTix)}"

# SSE bind defaults (image already sets these; guard anyway).
export MCP_SSE_HOST="${MCP_SSE_HOST:-0.0.0.0}"
export PORT="${PORT:-8001}"

echo "[schema-search] db     : ${MYSQL_HOST}:${MYSQL_PORT:-3306}/${MYSQL_DATABASE}"
echo "[schema-search] user   : ${MYSQL_USER}"
echo "[schema-search] bind   : ${MCP_SSE_HOST}:${PORT}"

# Hand off to the server (becomes PID 1 for clean signals).
exec python3 /app/server.py
