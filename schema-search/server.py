#!/usr/bin/env python3
# =============================================================================
# schema-search/server.py
# -----------------------------------------------------------------------------
# A "light RAG" MCP server for the IMXTripTix database.
#
# WHAT IT IS (and why it exists)
#   Qwen3-Coder hallucinates table/column names because it cannot see your
#   schema. Your schema is far too large to paste into every prompt. This server
#   solves that with RETRIEVAL: for each natural-language question, it returns
#   ONLY the handful of tables most relevant to that question, as compact schema
#   definitions the model can copy exact names from. No embeddings, no vector DB,
#   no GPU — just keyword scoring over information_schema. That's the "light" in
#   light RAG (Tier 1).
#
# HOW IT WORKS
#   1. At startup it reads the full column/table catalog from information_schema
#      ONCE and caches it in memory (fast, read-only).
#   2. It exposes MCP tools over SSE/HTTP (same transport as your mysql-mcp), so
#      it drops onto llm.network and ollmcp reaches it by name, e.g.
#      http://schemasearch:8001/sse
#   3. schema_search(question) tokenizes the question, expands domain synonyms
#      (department -> agency/dept/station...), scores every table by keyword
#      overlap against table names, column names, and comments, and returns the
#      top-K tables' definitions. The model then writes SQL using REAL names.
#
# WHY A SEPARATE SERVER (answering "does it compile into the image?")
#   Yes — this file is baked into ITS OWN container image built by the same
#   GitHub Actions -> GHCR pipeline (a new matrix leg). It runs as a third,
#   independent service on llm.network alongside ollama and mysqlmcp. We keep it
#   separate from the upstream mysql-mcp package (which we don't want to fork),
#   and it means the retriever can be updated/redeployed on its own.
#
# SAFETY
#   Strictly read-only: it issues only information_schema and (optional) LIMITed
#   SELECTs. Reuse your existing read-only 'ollama' DB grant.
# =============================================================================

import os
import re
import sys
import time
import threading

try:
    import mysql.connector as mysql
except ImportError:
    sys.exit("mysql-connector-python missing — build inside the provided image.")

# FastMCP is the same MCP server framework the upstream mysql-mcp uses. It gives
# us an SSE/HTTP transport and a simple @tool decorator.
try:
    from mcp.server.fastmcp import FastMCP
except ImportError:
    sys.exit("mcp (FastMCP) missing — build inside the provided image.")


# -----------------------------------------------------------------------------
# Configuration (all from env; mirrors the mysql-mcp connection settings)
# -----------------------------------------------------------------------------
DB = dict(
    host=os.environ.get("MYSQL_HOST", "10.89.0.1"),
    port=int(os.environ.get("MYSQL_PORT", "3306")),
    user=os.environ["MYSQL_USER"],
    password=os.environ["MYSQL_PASSWORD"],
    database=os.environ["MYSQL_DATABASE"],   # required: the schema to index
    connection_timeout=8,
)
# How long (seconds) before we refresh the cached catalog. Schemas rarely change,
# so an hour is plenty; set 0 to disable auto-refresh.
INDEX_TTL = int(os.environ.get("SCHEMA_INDEX_TTL", "3600"))

# SSE bind settings — same pattern as mysql-mcp. Default port 8001 so it doesn't
# collide with mysql-mcp's 8000.
SSE_HOST = os.environ.get("MCP_SSE_HOST", "0.0.0.0")
SSE_PORT = int(os.environ.get("PORT", "8001"))


# -----------------------------------------------------------------------------
# Domain synonym expansion
# -----------------------------------------------------------------------------
# WHY: users ask about "department" but the column may be "AgencyName" or
# "FDID". Mapping question words to the vocabulary actually used in a fire/EMS
# (NFIRS-style) schema dramatically improves which tables we retrieve. Tune this
# for your real column vocabulary as you learn it.
SYNONYMS = {
    "department": ["department", "dept", "agency", "fdid", "station", "company", "battalion"],
    "agency": ["agency", "department", "dept", "fdid"],
    "location": ["location", "address", "city", "state", "zip", "postal", "county",
                 "street", "latitude", "longitude", "geo", "region", "district"],
    "city": ["city", "municipality", "town", "location", "address"],
    "incident": ["incident", "fireincident", "call", "event", "run", "dispatch"],
    "dispatch": ["dispatch", "alarm", "notified", "enroute", "arrival"],
    "unit": ["unit", "apparatus", "vehicle", "resource", "company"],
    "personnel": ["personnel", "member", "responder", "staff", "crew", "firefighter"],
    "patient": ["patient", "casualty", "victim", "civilian", "injury", "medical"],
    "time": ["time", "date", "datetime", "timestamp", "created", "updated"],
    "type": ["type", "category", "code", "class", "kind", "subtype"],
    "fire": ["fire", "structure", "wildfire", "flame", "burn"],
    "vaccine": ["vaccine", "vaccination", "immunization", "dose"],
    "status": ["status", "state", "active", "disposition"],
}

# Words we ignore when scoring (too generic to be useful signal).
STOPWORDS = set("""
a an the is are was were be been being of in on at to for from by with and or not
do does did have has had how many count list show find get which what where when
that this these those it its there their them me my our your please can could would
""".split())


# -----------------------------------------------------------------------------
# In-memory catalog + thread-safe (re)build
# -----------------------------------------------------------------------------
_catalog = {"built_at": 0.0, "tables": {}}   # tables[name] = {"comment":..., "cols":[...]}
_lock = threading.Lock()


def _connect():
    return mysql.connect(**DB)


def _build_index():
    """Read the full catalog from information_schema and cache it in memory.

    We store, per table: the table comment and a list of (column, type, key,
    comment). We also precompute a lowercase 'search blob' per table so scoring
    is a cheap substring/keyword check instead of re-reading strings each call.
    """
    conn = _connect()
    cur = conn.cursor()

    # Table-level comments (often describe the table's purpose — strong signal).
    cur.execute(
        """
        SELECT TABLE_NAME, TABLE_COMMENT
        FROM information_schema.TABLES
        WHERE TABLE_SCHEMA = %s
        """,
        (DB["database"],),
    )
    table_comments = {t: (c or "") for t, c in cur.fetchall()}

    # All columns in order.
    cur.execute(
        """
        SELECT TABLE_NAME, COLUMN_NAME, COLUMN_TYPE, COLUMN_KEY, COLUMN_COMMENT
        FROM information_schema.COLUMNS
        WHERE TABLE_SCHEMA = %s
        ORDER BY TABLE_NAME, ORDINAL_POSITION
        """,
        (DB["database"],),
    )

    tables = {}
    for tname, col, ctype, key, comment in cur.fetchall():
        entry = tables.setdefault(
            tname,
            {"comment": table_comments.get(tname, ""), "cols": [], "blob": ""},
        )
        entry["cols"].append(
            {"name": col, "type": ctype, "key": key, "comment": comment or ""}
        )

    # Precompute a lowercase search blob per table: table name + comment + every
    # column name + column comment. This is what we keyword-match against.
    for tname, entry in tables.items():
        parts = [tname, entry["comment"]]
        for c in entry["cols"]:
            parts.append(c["name"])
            parts.append(c["comment"])
        entry["blob"] = " ".join(parts).lower()

    cur.close()
    conn.close()

    with _lock:
        _catalog["tables"] = tables
        _catalog["built_at"] = time.time()

    return len(tables)


def _ensure_fresh():
    """Rebuild the cache if it's empty or past its TTL."""
    if not _catalog["tables"]:
        _build_index()
    elif INDEX_TTL and (time.time() - _catalog["built_at"] > INDEX_TTL):
        _build_index()


def _tokenize(text):
    """Lowercase, split on non-word chars, drop stopwords/short tokens."""
    toks = re.split(r"[^a-z0-9]+", text.lower())
    return [t for t in toks if len(t) > 2 and t not in STOPWORDS]


def _expand(tokens):
    """Add domain synonyms so 'department' also matches agency/fdid/station/etc."""
    expanded = set(tokens)
    for t in tokens:
        for key, syns in SYNONYMS.items():
            if t == key or t in syns:
                expanded.update(syns)
    return expanded


def _score_table(entry, terms):
    """Score one table against the expanded query terms.

    Weighting rationale:
      * A term appearing in a COLUMN NAME is the strongest signal that the table
        can answer the question -> weight 4.
      * The TABLE NAME itself is also strong -> weight 5 (checked separately).
      * Appearances in comments are useful but weaker -> weight 1 via the blob.
    """
    score = 0
    # Column-name hits (strong).
    colnames = " ".join(c["name"].lower() for c in entry["cols"])
    for term in terms:
        if term in colnames:
            score += 4
    # Comment/blob hits (weaker, but catches semantic matches in descriptions).
    blob = entry["blob"]
    for term in terms:
        if term in blob:
            score += 1
    return score


def _format_table(tname, entry, max_cols=60):
    """Render a compact, model-friendly definition the LLM can copy names from."""
    lines = [f"### {tname}"]
    if entry["comment"]:
        lines.append(f"_{entry['comment']}_")
    shown = entry["cols"][:max_cols]
    for c in shown:
        key = " 🔑" if c["key"] == "PRI" else (" 🔗" if c["key"] in ("MUL", "UNI") else "")
        cmt = f" — {c['comment']}" if c["comment"] else ""
        lines.append(f"- `{c['name']}` {c['type']}{key}{cmt}")
    if len(entry["cols"]) > max_cols:
        lines.append(f"- … (+{len(entry['cols']) - max_cols} more columns)")
    return "\n".join(lines)


# -----------------------------------------------------------------------------
# MCP server + tools
# -----------------------------------------------------------------------------
mcp = FastMCP("schema-search")
# Bind host/port for SSE. (FastMCP reads these from its settings object.)
mcp.settings.host = SSE_HOST
mcp.settings.port = SSE_PORT


@mcp.tool()
def schema_search(question: str, top_k: int = 5) -> str:
    """Return the schema definitions of the tables MOST relevant to `question`.

    Use this FIRST, before writing SQL, to discover the exact table and column
    names that pertain to the user's question. Copy names verbatim from the
    result; do not invent names.

    Args:
        question: the user's natural-language question.
        top_k: how many tables to return (default 5).
    """
    _ensure_fresh()
    terms = _expand(_tokenize(question))
    if not terms:
        return "No searchable keywords in question. Try naming a concept (e.g. department, location, incident)."

    scored = []
    for tname, entry in _catalog["tables"].items():
        s = _score_table(entry, terms)
        # Bonus if a term appears in the TABLE NAME itself (strongest signal).
        low = tname.lower()
        for term in terms:
            if term in low:
                s += 5
        if s > 0:
            scored.append((s, tname, entry))

    if not scored:
        return (f"No tables matched. Keywords tried: {sorted(terms)}. "
                f"Use list_all_tables to browse, or search_columns for a specific term.")

    scored.sort(key=lambda x: (-x[0], x[1]))
    top = scored[:max(1, top_k)]

    header = (f"Top {len(top)} tables relevant to: {question!r}\n"
              f"(matched keywords: {sorted(terms)})\n")
    blocks = [header] + [_format_table(t, e) for _, t, e in top]
    return "\n\n".join(blocks)


@mcp.tool()
def search_columns(term: str, limit: int = 50) -> str:
    """List every column whose NAME contains `term` (case-insensitive).

    Useful when you know the concept word but not the table — e.g. term='agency'
    to find all agency-related columns across the schema.
    """
    _ensure_fresh()
    t = term.lower()
    hits = []
    for tname, entry in _catalog["tables"].items():
        for c in entry["cols"]:
            if t in c["name"].lower():
                hits.append(f"- {tname}.{c['name']} ({c['type']})")
                if len(hits) >= limit:
                    break
        if len(hits) >= limit:
            break
    return "\n".join(hits) if hits else f"No column name contains '{term}'."


@mcp.tool()
def get_table(table_name: str) -> str:
    """Return the full column definition for one exact table name."""
    _ensure_fresh()
    entry = _catalog["tables"].get(table_name)
    if not entry:
        # Offer near-matches to help the model recover from a wrong guess.
        low = table_name.lower()
        near = [t for t in _catalog["tables"] if low in t.lower()][:10]
        hint = f" Did you mean: {', '.join(near)}?" if near else ""
        return f"No table named '{table_name}'.{hint}"
    return _format_table(table_name, entry, max_cols=1000)


@mcp.tool()
def list_all_tables() -> str:
    """List every table name in the schema (names only, for browsing)."""
    _ensure_fresh()
    names = sorted(_catalog["tables"].keys())
    return f"{len(names)} tables:\n" + "\n".join(f"- {n}" for n in names)


if __name__ == "__main__":
    # Build the index eagerly at startup so the first query is fast and any DB
    # connectivity problem fails loudly here rather than on first tool call.
    n = _build_index()
    print(f"[schema-search] indexed {n} tables from {DB['database']} "
          f"on {DB['host']}:{DB['port']}", flush=True)
    print(f"[schema-search] serving SSE on {SSE_HOST}:{SSE_PORT}", flush=True)
    # SSE transport, same as mysql-mcp, so ollmcp connects the same way.
    mcp.run(transport="sse")
