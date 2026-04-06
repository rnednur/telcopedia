"""Article generator — implements the 9-step pipeline per table.

Steps:
  1. BigQuery INFORMATION_SCHEMA → column names, types, descriptions
  2. Sample 10K rows → infer value ranges, null rates, enum values
  3. Query partition stats → row count, date range, freshness
  4. LLM pass: generate description + gotchas
  5. Cross-reference graph: find existing JOIN_KEY edges → populate Related tables
  6. Render markdown using Jinja2 template
  7. Write to GCS: gs://{bucket}/wiki/tables/{table_id}.md
  8. Upsert :Table node in graph with wiki_path and metadata
  9. Embed article → upsert into pgvector index
"""
from __future__ import annotations

import datetime
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader

from config import settings
from wiki.generator.bq_client import BigQueryClient, TableMeta
from wiki.generator.llm_adapter import LLMAdapter

log = logging.getLogger(__name__)

_TEMPLATES_DIR = Path(__file__).parent / "templates"


@dataclass
class GeneratedArticle:
    table_id: str
    dataset: str
    gcs_path: str
    markdown: str
    version: int
    node_metadata: dict[str, Any]


@dataclass
class ArticleContext:
    """Everything needed to render a table article template."""
    table_id: str
    dataset: str
    domain: str
    contexts: list[str]
    temporal_resolution: str
    partition_column: str | None
    partition_type: str | None
    row_count: int
    freshness_sla: str
    version: int
    updated_at: str
    staleness_status: str
    description: str
    key_columns: list[dict]
    business_rules: list[str]
    common_queries: list[str]
    gotchas: list[str]
    related_tables: list[dict]
    join_reliability: list[dict]


class ArticleGenerator:
    def __init__(
        self,
        bq_client: BigQueryClient,
        gcs_writer: "GCSWriter",
        graph_client: "GraphClient | None" = None,
        embedder: "Embedder | None" = None,
        llm: LLMAdapter | None = None,
    ):
        self._bq = bq_client
        self._gcs = gcs_writer
        self._graph = graph_client
        self._embedder = embedder
        self._llm = llm  # lazily instantiated on first use
        self._jinja = Environment(
            loader=FileSystemLoader(str(_TEMPLATES_DIR)),
            trim_blocks=True,
            lstrip_blocks=True,
        )
        self._jinja.filters["format_number"] = lambda n: f"{n:,}"

    def generate_table_article(
        self,
        table_id: str,
        dataset: str | None = None,
        force_refresh: bool = False,
        domain: str = "unknown",
        contexts: list[str] | None = None,
    ) -> GeneratedArticle:
        """Full 9-step pipeline for a single table."""
        dataset = dataset or settings.bq_dataset
        log.info("Generating article for %s.%s", dataset, table_id)

        # ── Step 1+2+3: BigQuery introspection ──────────────────────────────
        meta: TableMeta = self._bq.get_table_meta(table_id, sample_rows=settings.bq_sample_rows)

        # ── Step 4: LLM pass ────────────────────────────────────────────────
        col_dicts = [
            {
                "name": col.name,
                "type": col.data_type,
                "description": col.description,
                "null_rate": next((s.null_rate for s in meta.column_stats if s.name == col.name), 0.0),
                "min_val": next((s.min_val for s in meta.column_stats if s.name == col.name), None),
                "max_val": next((s.max_val for s in meta.column_stats if s.name == col.name), None),
                "distinct_count": next((s.distinct_count for s in meta.column_stats if s.name == col.name), None),
            }
            for col in meta.columns
        ]
        if self._llm is None:
            self._llm = LLMAdapter()
        llm_content = self._llm.generate_table_content(
            table_id=table_id,
            dataset=dataset,
            bq_description=meta.description,
            columns=col_dicts,
        )

        # ── Step 5: Graph cross-reference ────────────────────────────────────
        related_tables: list[dict] = []
        join_reliability: list[dict] = []
        if self._graph:
            related_tables = self._graph.get_related_tables(table_id)
            join_reliability = self._graph.get_join_reliability(table_id)

        # ── Step 6: Render markdown ──────────────────────────────────────────
        key_columns = self._build_key_columns(meta.columns, meta.column_stats)
        ctx = ArticleContext(
            table_id=table_id,
            dataset=dataset,
            domain=domain,
            contexts=contexts or [],
            temporal_resolution=self._infer_temporal_resolution(meta),
            partition_column=meta.partition_column,
            partition_type=meta.partition_type,
            row_count=meta.row_count,
            freshness_sla="unknown",
            version=1,
            updated_at=datetime.date.today().isoformat(),
            staleness_status="FRESH",
            description=llm_content.get("description", meta.description or ""),
            key_columns=key_columns,
            business_rules=llm_content.get("business_rules", []),
            common_queries=llm_content.get("common_queries", []),
            gotchas=llm_content.get("gotchas", []),
            related_tables=related_tables,
            join_reliability=join_reliability,
        )
        markdown = self._render_table(ctx)

        # ── Step 7: Write to GCS ─────────────────────────────────────────────
        gcs_path = f"wiki/tables/{table_id}.md"
        self._gcs.write(gcs_path, markdown)
        log.info("Written article to %s", gcs_path)

        # ── Step 8: Upsert graph node ─────────────────────────────────────────
        node_metadata = {
            "table_id": table_id,
            "dataset": dataset,
            "domain": domain,
            "row_count": meta.row_count,
            "staleness_status": "FRESH",
            "wiki_path": gcs_path,
            "version": 1,
        }
        if self._graph:
            self._graph.upsert_table_node(table_id, **node_metadata)

        # ── Step 9: Embed article ─────────────────────────────────────────────
        if self._embedder:
            self._embedder.upsert(
                node_id=table_id,
                node_type="Table",
                article_path=gcs_path,
                article_text=markdown,
                context_ids=contexts or [],
                domain=domain,
            )

        return GeneratedArticle(
            table_id=table_id,
            dataset=dataset,
            gcs_path=gcs_path,
            markdown=markdown,
            version=1,
            node_metadata=node_metadata,
        )

    def _render_table(self, ctx: ArticleContext) -> str:
        tmpl = self._jinja.get_template("table.md.j2")
        return tmpl.render(**ctx.__dict__)

    def _build_key_columns(self, columns, stats) -> list[dict]:
        """Build key_columns list for template rendering (top 15 cols, or all if fewer)."""
        stat_map = {s.name: s for s in stats}
        result = []
        for col in columns[:15]:
            st = stat_map.get(col.name)
            notes = []
            if col.is_partition:
                notes.append("partition key")
            if st and st.null_rate > 0.1:
                notes.append(f"{st.null_rate:.0%} null")
            result.append({
                "name": col.name,
                "type": col.data_type,
                "description": col.description,
                "notes": "; ".join(notes) if notes else "",
            })
        return result

    @staticmethod
    def _infer_temporal_resolution(meta: TableMeta) -> str:
        if not meta.partition_column:
            return "no partitioning"
        ptype = (meta.partition_type or "").upper()
        col_lower = meta.partition_column.lower()
        if ptype == "HOUR" or "hour" in col_lower:
            return "1 hour"
        if "min" in col_lower:
            return "15 min"
        if ptype == "DAY" or "day" in col_lower:
            return "daily"
        return "event-driven"
