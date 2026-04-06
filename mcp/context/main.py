"""MCP-2: Context Management Server.

Manages context definitions — named groupings of tables for each use case.
"""
from __future__ import annotations

import logging

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from config import settings

log = logging.getLogger(__name__)

app = FastAPI(
    title="Telcopedia MCP-2: Context Management",
    description="Manages context definitions and infers context from natural language queries.",
    version="0.1.0",
)


# ── Request / Response models ──────────────────────────────────────────────

class CreateContextRequest(BaseModel):
    name: str
    description: str
    table_ids: list[str]
    owner_team: str = "unassigned"
    domain: str = "unknown"


class InferContextRequest(BaseModel):
    nl_query: str
    top_k: int = 3


class GetContextProfileRequest(BaseModel):
    context_id: str


class AddTableToContextRequest(BaseModel):
    context_id: str
    table_id: str
    primary: bool = False


# ── Health ─────────────────────────────────────────────────────────────────

@app.get("/health")
async def health():
    return {"status": "ok", "service": "mcp-context"}


# ── Tools ──────────────────────────────────────────────────────────────────

@app.post("/tools/create_context")
async def create_context(req: CreateContextRequest):
    """Create a new context node, add table memberships, write context article."""
    import psycopg2
    import re
    from jinja2 import Environment, FileSystemLoader
    from wiki.generator.gcs_writer import GCSWriter
    from graph.queries import add_table_to_context

    context_id = re.sub(r"[^a-z0-9_]", "_", req.name.lower())
    conn = psycopg2.connect(settings.database_url_sync)

    with conn.cursor() as cur:
        cur.execute("LOAD 'age'; SET search_path = ag_catalog, \"$user\", public;")
        cur.execute(
            f"SELECT * FROM cypher('{settings.age_graph}', $$ "
            f"MERGE (c:Context {{context_id: '{context_id}'}}) "
            f"SET c.name = '{req.name}', "
            f"    c.description = '{req.description[:200]}', "
            f"    c.owner_team = '{req.owner_team}', "
            f"    c.domain = '{req.domain}' "
            f"RETURN c.context_id "
            f"$$) AS (ctx_id agtype)"
        )
    conn.commit()

    for table_id in req.table_ids:
        add_table_to_context(conn, table_id, context_id, primary=(table_id == req.table_ids[0]))

    conn.close()
    return {
        "context_id": context_id,
        "name": req.name,
        "tables_added": len(req.table_ids),
        "status": "created",
    }


@app.post("/tools/infer_context_from_query")
async def infer_context_from_query(req: InferContextRequest):
    """Two-stage entity extraction + graph lookup to infer context from NL query."""
    from wiki.generator.llm_adapter import LLMAdapter
    import psycopg2

    llm = LLMAdapter()
    entities = llm.extract_entities_from_query(req.nl_query)

    # Stage 2: simple keyword match against context names in graph
    conn = psycopg2.connect(settings.database_url_sync)
    with conn.cursor() as cur:
        cur.execute("LOAD 'age'; SET search_path = ag_catalog, \"$user\", public;")
        cur.execute(
            f"SELECT * FROM cypher('{settings.age_graph}', $$ "
            f"MATCH (c:Context) RETURN c.context_id, c.name, c.domain "
            f"$$) AS (context_id agtype, name agtype, domain agtype)"
        )
        rows = cur.fetchall()
    conn.close()

    import json
    all_contexts = [
        {"context_id": json.loads(r[0]), "name": json.loads(r[1]), "domain": json.loads(r[2]) if r[2] else "unknown"}
        for r in rows
    ]

    # Score by domain signal overlap
    scored = []
    for ctx in all_contexts:
        score = 0.0
        domain_lower = (ctx.get("domain") or "").lower()
        for signal in entities.get("domain_signals", []):
            if signal.lower() in domain_lower:
                score += 0.5
        for noun in entities.get("table_nouns", []):
            if noun.lower() in (ctx.get("name") or "").lower():
                score += 0.3
        scored.append({**ctx, "confidence": round(min(score, 1.0), 3)})

    scored.sort(key=lambda x: x["confidence"], reverse=True)
    return {"inferred_contexts": scored[:req.top_k], "extracted_entities": entities}


@app.get("/tools/list_contexts")
async def list_contexts(domain: str | None = None):
    """List all contexts with member counts."""
    import psycopg2
    import json

    conn = psycopg2.connect(settings.database_url_sync)
    with conn.cursor() as cur:
        cur.execute("LOAD 'age'; SET search_path = ag_catalog, \"$user\", public;")
        cur.execute(
            f"SELECT * FROM cypher('{settings.age_graph}', $$ "
            f"MATCH (c:Context) RETURN c.context_id, c.name, c.domain, c.owner_team "
            f"$$) AS (context_id agtype, name agtype, domain agtype, owner_team agtype)"
        )
        rows = cur.fetchall()
    conn.close()

    contexts = [
        {
            "context_id": json.loads(r[0]),
            "name": json.loads(r[1]),
            "domain": json.loads(r[2]) if r[2] else "unknown",
            "owner_team": json.loads(r[3]) if r[3] else "unassigned",
        }
        for r in rows
    ]
    if domain:
        contexts = [c for c in contexts if c["domain"].lower() == domain.lower()]
    return {"contexts": contexts, "total": len(contexts)}


@app.post("/tools/add_table_to_context")
async def add_table_to_context_endpoint(req: AddTableToContextRequest):
    import psycopg2
    from graph.queries import add_table_to_context

    conn = psycopg2.connect(settings.database_url_sync)
    with conn.cursor() as cur:
        cur.execute("LOAD 'age'; SET search_path = ag_catalog, \"$user\", public;")
    add_table_to_context(conn, req.table_id, req.context_id, req.primary)
    conn.close()
    return {"status": "added", "table_id": req.table_id, "context_id": req.context_id}
