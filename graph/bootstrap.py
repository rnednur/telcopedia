"""Graph bootstrap — parse wiki articles from GCS → seed the AGE property graph.

Runs once (or idempotently) after Phase 1 article generation is complete.
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field

from config import settings

log = logging.getLogger(__name__)

_WIKILINK_RE = re.compile(r"\[\[([^\]|#]+?)(?:\|[^\]]+)?\]\]")
_RELATED_TABLES_H2 = re.compile(r"^## Related tables", re.MULTILINE)
_DOMAIN_RE = re.compile(r"^\*\*Domain\*\*:\s*\[\[(.+?)\]\]", re.MULTILINE)
_CONTEXT_RE = re.compile(r"^\*\*Context membership\*\*:(.+)$", re.MULTILINE)


@dataclass
class ParsedArticle:
    table_id: str
    domain: str
    context_ids: list[str]
    related_tables: list[str]       # raw table IDs extracted from Related tables section
    raw_markdown: str


def parse_table_article(table_id: str, markdown: str) -> ParsedArticle:
    """Extract structural metadata from a rendered table article."""
    domain = "unknown"
    m = _DOMAIN_RE.search(markdown)
    if m:
        domain = m.group(1).strip()

    context_ids: list[str] = []
    m = _CONTEXT_RE.search(markdown)
    if m:
        context_ids = _WIKILINK_RE.findall(m.group(1))

    # Extract related tables from the ## Related tables section
    related: list[str] = []
    sec_match = _RELATED_TABLES_H2.search(markdown)
    if sec_match:
        section = markdown[sec_match.end():]
        # Take lines up to the next ## heading
        next_heading = re.search(r"^##", section, re.MULTILINE)
        if next_heading:
            section = section[: next_heading.start()]
        related = _WIKILINK_RE.findall(section)
        # Filter out things that look like context/ paths
        related = [r for r in related if "/" not in r]

    return ParsedArticle(
        table_id=table_id,
        domain=domain,
        context_ids=context_ids,
        related_tables=related,
        raw_markdown=markdown,
    )


class GraphBootstrapper:
    def __init__(self, gcs: "GCSWriter", db_url: str | None = None):
        self._gcs = gcs
        self._db_url = db_url or settings.database_url_sync

    def _get_conn(self):
        import psycopg2  # lazy import
        conn = psycopg2.connect(self._db_url)
        with conn.cursor() as cur:
            cur.execute("LOAD 'age'; SET search_path = ag_catalog, \"$user\", public;")
        conn.commit()
        return conn

    def bootstrap_from_gcs(self) -> dict:
        """
        Walk all table articles in GCS, parse backlinks, and seed the graph.
        Returns a summary dict with counts.
        """
        from graph.queries import upsert_table_node, upsert_join_edge, add_table_to_context  # lazy
        conn = self._get_conn()
        article_paths = self._gcs.list_prefix("wiki/tables/")
        table_paths = [p for p in article_paths if p.endswith(".md") and "index" not in p]

        log.info("Bootstrapping graph from %d table articles", len(table_paths))
        parsed: list[ParsedArticle] = []

        for path in table_paths:
            try:
                markdown = self._gcs.read(path)
                table_id = path.split("/")[-1].replace(".md", "")
                article = parse_table_article(table_id, markdown)
                parsed.append(article)
            except Exception as exc:
                log.warning("Failed to parse %s: %s", path, exc)

        # Pass 1: upsert all :Table nodes
        for art in parsed:
            upsert_table_node(
                conn,
                art.table_id,
                domain=art.domain,
                wiki_path=f"wiki/tables/{art.table_id}.md",
                staleness_status="FRESH",
            )

        # Pass 2: create :Context nodes + BELONGS_TO edges
        all_contexts: set[str] = set()
        for art in parsed:
            for ctx in art.context_ids:
                all_contexts.add(ctx)
        for ctx_id in all_contexts:
            self._upsert_context_node(conn, ctx_id)
        for art in parsed:
            for ctx_id in art.context_ids:
                add_table_to_context(conn, art.table_id, ctx_id)

        # Pass 3: create JOIN_KEY edges from backlinks
        edge_count = 0
        for art in parsed:
            for related_id in art.related_tables:
                # Only create edge if target table exists in parsed set
                if any(p.table_id == related_id for p in parsed):
                    upsert_join_edge(
                        conn,
                        src_table=art.table_id,
                        src_col=f"{art.table_id}_id",       # placeholder — refined by validate_join_key
                        tgt_table=related_id,
                        tgt_col=f"{related_id}_id",
                        reliability_score=0.5,
                        validated_count=0,
                    )
                    edge_count += 1

        conn.close()
        summary = {
            "tables_processed": len(parsed),
            "contexts_created": len(all_contexts),
            "join_edges_created": edge_count,
        }
        log.info("Bootstrap complete: %s", summary)
        return summary

    def _upsert_context_node(self, conn, context_id: str) -> None:  # noqa: D102
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT * FROM cypher('{settings.age_graph}', $$ "
                f"MERGE (c:Context {{context_id: '{context_id}'}}) "
                f"SET c.name = '{context_id}' "
                f"RETURN c.context_id "
                f"$$) AS (ctx_id agtype)"
            )
        conn.commit()
