"""MCP-3: Asset Search Server.

The primary retrieval interface — combines hybrid search over wiki embeddings
with graph traversal to assemble a full SQL context payload.
"""
from __future__ import annotations

import logging

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from config import settings

log = logging.getLogger(__name__)

app = FastAPI(
    title="Telcopedia MCP-3: Asset Search",
    description="Hybrid BM25 + vector search over wiki articles with graph expansion.",
    version="0.1.0",
)


# ── Request / Response models ──────────────────────────────────────────────

class SearchAssetsRequest(BaseModel):
    query: str
    context_ids: list[str] = []
    top_k: int = 10


class GetJoinPathsRequest(BaseModel):
    table_ids: list[str]
    max_hops: int = 3


class AssembleSQLContextRequest(BaseModel):
    nl_query: str
    context_ids: list[str] = []


class GetTableArticleRequest(BaseModel):
    table_id: str


class RecordQueryFeedbackRequest(BaseModel):
    query_id: str
    nl_query: str
    success: bool
    failure_mode: str | None = None   # wrong_table | wrong_join | wrong_column
    generated_sql: str | None = None
    corrected_sql: str | None = None
    tables_used: list[str] = []
    joins_used: list[dict] = []


# ── Health ─────────────────────────────────────────────────────────────────

@app.get("/health")
async def health():
    return {"status": "ok", "service": "mcp-search"}


# ── Hybrid Search Implementation ──────────────────────────────────────────

def _bm25_search(query: str, context_ids: list[str], limit: int = 20) -> list[dict]:
    """Full-text search using tsvector column in wiki_embeddings."""
    import psycopg2

    conn = psycopg2.connect(settings.database_url_sync)
    try:
        with conn.cursor() as cur:
            if context_ids:
                cur.execute(
                    """
                    SELECT node_id, node_type, article_path,
                           ts_rank(to_tsvector('english', article_text),
                                   plainto_tsquery('english', %s)) AS score
                    FROM wiki_embeddings
                    WHERE to_tsvector('english', article_text) @@ plainto_tsquery('english', %s)
                      AND context_ids && %s::text[]
                    ORDER BY score DESC
                    LIMIT %s
                    """,
                    (query, query, context_ids, limit),
                )
            else:
                cur.execute(
                    """
                    SELECT node_id, node_type, article_path,
                           ts_rank(to_tsvector('english', article_text),
                                   plainto_tsquery('english', %s)) AS score
                    FROM wiki_embeddings
                    WHERE to_tsvector('english', article_text) @@ plainto_tsquery('english', %s)
                    ORDER BY score DESC
                    LIMIT %s
                    """,
                    (query, query, limit),
                )
            rows = cur.fetchall()
        return [{"node_id": r[0], "node_type": r[1], "article_path": r[2], "bm25_score": float(r[3])} for r in rows]
    finally:
        conn.close()


def _vector_search(embedding: list[float], context_ids: list[str], limit: int = 20) -> list[dict]:
    """Cosine similarity search using pgvector."""
    import psycopg2
    from pgvector.psycopg2 import register_vector

    conn = psycopg2.connect(settings.database_url_sync)
    register_vector(conn)
    try:
        with conn.cursor() as cur:
            if context_ids:
                cur.execute(
                    """
                    SELECT node_id, node_type, article_path,
                           1 - (embedding <=> %s::vector) AS score
                    FROM wiki_embeddings
                    WHERE context_ids && %s::text[]
                    ORDER BY score DESC
                    LIMIT %s
                    """,
                    (embedding, context_ids, limit),
                )
            else:
                cur.execute(
                    """
                    SELECT node_id, node_type, article_path,
                           1 - (embedding <=> %s::vector) AS score
                    FROM wiki_embeddings
                    ORDER BY score DESC
                    LIMIT %s
                    """,
                    (embedding, limit),
                )
            rows = cur.fetchall()
        return [{"node_id": r[0], "node_type": r[1], "article_path": r[2], "vec_score": float(r[3])} for r in rows]
    finally:
        conn.close()


def _rrf_fusion(bm25: list[dict], vec: list[dict], k: int = 60) -> list[dict]:
    """Reciprocal Rank Fusion of two ranked lists."""
    scores: dict[str, float] = {}
    meta: dict[str, dict] = {}

    for rank, item in enumerate(bm25, 1):
        nid = item["node_id"]
        scores[nid] = scores.get(nid, 0.0) + 1.0 / (k + rank)
        meta[nid] = item

    for rank, item in enumerate(vec, 1):
        nid = item["node_id"]
        scores[nid] = scores.get(nid, 0.0) + 1.0 / (k + rank)
        meta[nid] = {**meta.get(nid, {}), **item}

    fused = [{"node_id": nid, **meta[nid], "rrf_score": score}
             for nid, score in sorted(scores.items(), key=lambda x: -x[1])]
    return fused


# ── Tool endpoints ────────────────────────────────────────────────────────

@app.post("/tools/search_assets")
async def search_assets(req: SearchAssetsRequest):
    """Full hybrid search: BM25 + vector + RRF + graph expansion + reliability re-rank."""
    from wiki.generator.embedder import Embedder

    embedder = Embedder()
    q_vec = embedder.embed(req.query)

    bm25_results = _bm25_search(req.query, req.context_ids, limit=20)
    vec_results = _vector_search(q_vec, req.context_ids, limit=20)
    fused = _rrf_fusion(bm25_results, vec_results, k=settings.rrf_k)

    # TODO Phase 3: graph expansion of top-5 results
    results = fused[:req.top_k]
    return {"query": req.query, "results": results, "total": len(results)}


@app.post("/tools/get_join_paths")
async def get_join_paths(req: GetJoinPathsRequest):
    """Find all join paths between a list of tables."""
    from graph.queries import find_join_paths
    import psycopg2

    if len(req.table_ids) < 2:
        raise HTTPException(status_code=400, detail="Provide at least 2 table_ids")

    conn = psycopg2.connect(settings.database_url_sync)
    with conn.cursor() as cur:
        cur.execute("LOAD 'age'; SET search_path = ag_catalog, \"$user\", public;")
    conn.commit()

    paths = []
    for i in range(len(req.table_ids) - 1):
        src = req.table_ids[i]
        tgt = req.table_ids[i + 1]
        found = find_join_paths(conn, src, tgt, max_hops=req.max_hops)
        paths.extend([
            {"from": src, "to": tgt, "hops": p.hops, "reliability_score": p.reliability_score}
            for p in found
        ])
    conn.close()
    return {"join_paths": paths}


@app.post("/tools/assemble_sql_context")
async def assemble_sql_context(req: AssembleSQLContextRequest):
    """Orchestrate search + join path + business rules into a full SQL context payload."""
    import httpx

    # Step 1: infer context if not provided
    context_ids = req.context_ids
    if not context_ids:
        async with httpx.AsyncClient() as client:
            resp = await client.post(
                f"{settings.mcp_context_url}/tools/infer_context_from_query",
                json={"nl_query": req.nl_query, "top_k": 2},
                timeout=10,
            )
            if resp.status_code == 200:
                inferred = resp.json().get("inferred_contexts", [])
                context_ids = [c["context_id"] for c in inferred if c.get("confidence", 0) > 0.3]

    # Step 2: hybrid search for relevant articles
    search_resp = await search_assets(SearchAssetsRequest(
        query=req.nl_query,
        context_ids=context_ids,
        top_k=10,
    ))

    table_results = [r for r in search_resp["results"] if r.get("node_type") == "Table"]
    table_ids = [r["node_id"] for r in table_results[:5]]

    # Step 3: fetch article markdown for top tables
    from wiki.generator.gcs_writer import GCSWriter
    gcs = GCSWriter()
    articles = []
    for r in table_results[:5]:
        try:
            md = gcs.read(r["article_path"])
            articles.append({
                "table_id": r["node_id"],
                "wiki_article": md,
                "relevance_score": r.get("rrf_score", 0),
            })
        except Exception:
            pass

    # Step 4: get join paths
    join_paths = []
    if len(table_ids) >= 2:
        jp_resp = await get_join_paths(GetJoinPathsRequest(table_ids=table_ids, max_hops=settings.max_join_hops))
        join_paths = jp_resp["join_paths"]

    token_estimate = sum(len(a["wiki_article"]) // 4 for a in articles)

    return {
        "nl_query": req.nl_query,
        "inferred_contexts": context_ids,
        "tables": articles,
        "join_paths": join_paths,
        "business_rules": [],    # TODO: extract from article Business rules sections
        "context_payload_tokens": token_estimate,
    }


@app.get("/tools/get_table_article")
async def get_table_article(table_id: str):
    """Return full wiki article markdown for a specific table."""
    from wiki.generator.gcs_writer import GCSWriter

    gcs = GCSWriter()
    path = f"wiki/tables/{table_id}.md"
    if not gcs.exists(path):
        raise HTTPException(status_code=404, detail=f"Article not found: {path}")
    return {"table_id": table_id, "article": gcs.read(path)}


@app.post("/tools/record_query_feedback")
async def record_query_feedback(req: RecordQueryFeedbackRequest):
    """Log query outcome and update graph reliability scores."""
    import psycopg2

    conn = psycopg2.connect(settings.database_url_sync)
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO query_feedback
                (query_id, nl_query, context_ids, generated_sql, corrected_sql,
                 success, failure_mode, tables_used, joins_used)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                req.query_id,
                req.nl_query,
                [],
                req.generated_sql,
                req.corrected_sql,
                req.success,
                req.failure_mode,
                req.tables_used,
                __import__("json").dumps(req.joins_used),
            ),
        )
    conn.commit()
    conn.close()

    # TODO Phase 4: update JOIN_KEY reliability scores based on feedback
    return {"status": "recorded", "query_id": req.query_id}
