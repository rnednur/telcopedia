"""MCP-1: Metadata Generation Server.

Generates and maintains wiki article content by analyzing BigQuery tables.
"""
from __future__ import annotations

import logging

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel

log = logging.getLogger(__name__)

app = FastAPI(
    title="Telcopedia MCP-1: Metadata Generation",
    description="Generates and refreshes wiki articles from BigQuery table metadata.",
    version="0.1.0",
)


# ── Request / Response models ──────────────────────────────────────────────

class GenerateTableArticleRequest(BaseModel):
    table_id: str
    dataset: str | None = None
    domain: str = "unknown"
    contexts: list[str] = []
    force_refresh: bool = False


class RefreshStaleArticlesRequest(BaseModel):
    staleness_threshold_days: int = 7


class ExtractConceptsRequest(BaseModel):
    table_id: str
    dataset: str | None = None


class DetectSchemaChangesRequest(BaseModel):
    table_id: str
    dataset: str | None = None


class ValidateJoinKeyRequest(BaseModel):
    src_table: str
    src_col: str
    tgt_table: str
    tgt_col: str
    dataset: str | None = None


# ── Health ─────────────────────────────────────────────────────────────────

@app.get("/health")
async def health():
    return {"status": "ok", "service": "mcp-metadata"}


# ── Tools ──────────────────────────────────────────────────────────────────

@app.post("/tools/generate_table_article")
async def generate_table_article(req: GenerateTableArticleRequest):
    """Run the 9-step article generation pipeline for a single table."""
    from config import settings
    from wiki.generator.article_generator import ArticleGenerator
    from wiki.generator.bq_client import BigQueryClient
    from wiki.generator.embedder import Embedder
    from wiki.generator.gcs_writer import GCSWriter
    from wiki.generator.llm_adapter import LLMAdapter

    bq = BigQueryClient(
        project=settings.bq_project_id,
        dataset=req.dataset or settings.bq_dataset,
    )
    gcs = GCSWriter()
    gen = ArticleGenerator(
        bq_client=bq,
        gcs_writer=gcs,
        llm=LLMAdapter(),
        embedder=Embedder(),
    )
    try:
        article = gen.generate_table_article(
            table_id=req.table_id,
            dataset=req.dataset,
            force_refresh=req.force_refresh,
            domain=req.domain,
            contexts=req.contexts,
        )
        return {
            "table_id": article.table_id,
            "gcs_path": article.gcs_path,
            "version": article.version,
            "status": "generated",
        }
    except Exception as exc:
        log.exception("Article generation failed for %s", req.table_id)
        raise HTTPException(status_code=500, detail=str(exc))


class TransformJsonToArticleRequest(BaseModel):
    json_input: str
    article_type: str = "table"   # table | context | concept
    article_name: str
    existing_tables: list[str] = []


@app.post("/tools/transform_json_to_article")
async def transform_json_to_article(req: TransformJsonToArticleRequest):
    """Use LLM to convert arbitrary metadata JSON into a wiki markdown article."""
    from wiki.generator.llm_adapter import LLMAdapter
    llm = LLMAdapter()
    markdown = llm.transform_json_to_article(
        json_input=req.json_input,
        article_type=req.article_type,
        article_name=req.article_name,
        existing_tables=req.existing_tables,
    )
    return {"markdown": markdown, "article_name": req.article_name, "article_type": req.article_type}


@app.post("/tools/refresh_stale_articles")
async def refresh_stale_articles(req: RefreshStaleArticlesRequest):
    """Refresh all articles whose staleness exceeds threshold."""
    # TODO Phase 4: query wiki_embeddings for stale entries, regenerate
    return {"refreshed": [], "message": "Not yet implemented — Phase 4"}


@app.post("/tools/extract_concepts")
async def extract_concepts(req: ExtractConceptsRequest):
    """Use LLM to extract KPI/metric concepts from a table and add to graph."""
    # TODO Phase 3: LLM extraction + graph node creation
    return {"concepts": [], "message": "Not yet implemented — Phase 3"}


@app.post("/tools/detect_schema_changes")
async def detect_schema_changes(req: DetectSchemaChangesRequest):
    """Compare current schema against stored snapshot, return diff."""
    from config import settings
    from wiki.generator.bq_client import BigQueryClient
    import psycopg2
    import json

    bq = BigQueryClient(
        project=settings.bq_project_id,
        dataset=req.dataset or settings.bq_dataset,
    )
    current = bq.get_schema_snapshot(req.table_id)

    conn = psycopg2.connect(settings.database_url_sync)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT columns FROM schema_snapshots WHERE table_id = %s ORDER BY snapshot_at DESC LIMIT 1",
            (req.table_id,),
        )
        row = cur.fetchone()
    conn.close()

    if not row:
        return {"has_changes": False, "message": "No previous snapshot found — this is the first run"}

    previous = row[0]
    diff = bq.diff_schemas(previous, current)
    return {"table_id": req.table_id, **diff}


@app.post("/tools/validate_join_key")
async def validate_join_key(req: ValidateJoinKeyRequest):
    """Run cardinality analysis on a join column pair and update graph edge."""
    from config import settings
    from google.cloud import bigquery

    client = bigquery.Client(project=settings.bq_project_id)
    dataset = req.dataset or settings.bq_dataset
    project = settings.bq_project_id

    query = f"""
    SELECT
        COUNT(*) as total_rows,
        COUNTIF(tgt.`{req.tgt_col}` IS NULL) as unmatched_count,
        APPROX_COUNT_DISTINCT(src.`{req.src_col}`) as distinct_src,
        APPROX_COUNT_DISTINCT(tgt.`{req.tgt_col}`) as distinct_tgt
    FROM `{project}.{dataset}.{req.src_table}` src
    LEFT JOIN `{project}.{dataset}.{req.tgt_table}` tgt
        ON src.`{req.src_col}` = tgt.`{req.tgt_col}`
    LIMIT 1000000
    """
    try:
        rows = list(client.query(query).result())
        row = rows[0]
        total = row.total_rows or 1
        reliability_score = 1.0 - (row.unmatched_count / total)
        return {
            "src_table": req.src_table,
            "src_col": req.src_col,
            "tgt_table": req.tgt_table,
            "tgt_col": req.tgt_col,
            "total_rows": total,
            "unmatched_count": row.unmatched_count,
            "distinct_src": row.distinct_src,
            "distinct_tgt": row.distinct_tgt,
            "reliability_score": round(reliability_score, 4),
        }
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))
