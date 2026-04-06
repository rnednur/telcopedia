"""Graph query library — wraps AGE/Cypher queries over AlloyDB.

All methods accept a psycopg2 connection (sync) since Apache AGE
is accessed via standard SQL with the `cypher()` function.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any

import psycopg2

from config import settings

log = logging.getLogger(__name__)

_GRAPH = settings.age_graph


@dataclass
class JoinPath:
    tables: list[str]
    join_columns: list[tuple[str, str]]
    reliability_score: float
    hops: int


@dataclass
class TableNode:
    table_id: str
    dataset: str
    domain: str
    row_count: int
    staleness_status: str
    wiki_path: str
    version: int


def _q(conn, cypher: str, params: dict | None = None) -> list[Any]:
    """Execute a Cypher query via AGE and return rows."""
    with conn.cursor() as cur:
        if params:
            cur.execute(
                f"SELECT * FROM cypher('{_GRAPH}', $$ {cypher} $$, %s) AS result(r agtype)",
                (json.dumps(params),),
            )
        else:
            cur.execute(
                f"SELECT * FROM cypher('{_GRAPH}', $$ {cypher} $$) AS result(r agtype)"
            )
        return cur.fetchall()


# ── Table nodes ──────────────────────────────────────────────────────────────

def upsert_table_node(conn, table_id: str, **props) -> None:
    """Create or update a :Table node."""
    props_json = json.dumps({"table_id": table_id, **props})
    cypher = """
    MERGE (t:Table {table_id: $table_id})
    SET t += $props
    RETURN t.table_id
    """
    with conn.cursor() as cur:
        cur.execute(
            f"SELECT * FROM cypher('{_GRAPH}', $$ "
            f"MERGE (t:Table {{table_id: '{table_id}'}}) "
            f"SET t.domain = '{props.get('domain', 'unknown')}', "
            f"    t.wiki_path = '{props.get('wiki_path', '')}', "
            f"    t.staleness_status = '{props.get('staleness_status', 'FRESH')}', "
            f"    t.row_count = {props.get('row_count', 0)} "
            f"RETURN t.table_id "
            f"$$) AS (table_id agtype)"
        )
    conn.commit()


def get_table_node(conn, table_id: str) -> TableNode | None:
    with conn.cursor() as cur:
        cur.execute(
            f"SELECT * FROM cypher('{_GRAPH}', $$ "
            f"MATCH (t:Table {{table_id: '{table_id}'}}) "
            f"RETURN t "
            f"$$) AS (t agtype)"
        )
        rows = cur.fetchall()
    if not rows:
        return None
    raw = json.loads(rows[0][0])
    p = raw.get("properties", {})
    return TableNode(
        table_id=p.get("table_id", table_id),
        dataset=p.get("dataset", ""),
        domain=p.get("domain", "unknown"),
        row_count=int(p.get("row_count", 0)),
        staleness_status=p.get("staleness_status", "FRESH"),
        wiki_path=p.get("wiki_path", ""),
        version=int(p.get("version", 1)),
    )


# ── Join edges ───────────────────────────────────────────────────────────────

def upsert_join_edge(
    conn,
    src_table: str,
    src_col: str,
    tgt_table: str,
    tgt_col: str,
    join_type: str = "INNER",
    cardinality: str = "unknown",
    reliability_score: float = 0.5,
    validated_count: int = 0,
) -> None:
    """Create or update a JOIN_KEY edge between two Column nodes."""
    src_col_id = f"{src_table}.{src_col}"
    tgt_col_id = f"{tgt_table}.{tgt_col}"
    with conn.cursor() as cur:
        # Ensure column nodes exist
        for col_id, tbl in [(src_col_id, src_table), (tgt_col_id, tgt_table)]:
            cur.execute(
                f"SELECT * FROM cypher('{_GRAPH}', $$ "
                f"MERGE (c:Column {{column_id: '{col_id}', table_id: '{tbl}'}}) "
                f"RETURN c.column_id "
                f"$$) AS (col_id agtype)"
            )
        # Ensure table nodes exist
        for tbl in [src_table, tgt_table]:
            cur.execute(
                f"SELECT * FROM cypher('{_GRAPH}', $$ "
                f"MERGE (t:Table {{table_id: '{tbl}'}}) "
                f"RETURN t.table_id "
                f"$$) AS (tbl_id agtype)"
            )
        # Create/update JOIN_KEY edge
        cur.execute(
            f"SELECT * FROM cypher('{_GRAPH}', $$ "
            f"MATCH (s:Column {{column_id: '{src_col_id}'}}), "
            f"      (t:Column {{column_id: '{tgt_col_id}'}}) "
            f"MERGE (s)-[r:JOIN_KEY]->(t) "
            f"SET r.join_type = '{join_type}', "
            f"    r.cardinality = '{cardinality}', "
            f"    r.reliability_score = {reliability_score}, "
            f"    r.validated_count = {validated_count} "
            f"RETURN r "
            f"$$) AS (r agtype)"
        )
    conn.commit()


def update_reliability_score(
    conn, src_col_id: str, tgt_col_id: str, delta: float
) -> float:
    """Increment reliability score by delta, clamp to [0, 1]. Returns new score."""
    with conn.cursor() as cur:
        cur.execute(
            f"SELECT * FROM cypher('{_GRAPH}', $$ "
            f"MATCH (s:Column {{column_id: '{src_col_id}'}})-[r:JOIN_KEY]->(t:Column {{column_id: '{tgt_col_id}'}}) "
            f"SET r.reliability_score = CASE "
            f"    WHEN r.reliability_score + {delta} > 1.0 THEN 1.0 "
            f"    WHEN r.reliability_score + {delta} < 0.0 THEN 0.0 "
            f"    ELSE r.reliability_score + {delta} END, "
            f"    r.validated_count = r.validated_count + 1 "
            f"RETURN r.reliability_score "
            f"$$) AS (score agtype)"
        )
        rows = cur.fetchall()
    conn.commit()
    return float(json.loads(rows[0][0])) if rows else 0.5


# ── Join path traversal ──────────────────────────────────────────────────────

def find_join_paths(
    conn, src_table_id: str, tgt_table_id: str, max_hops: int = 3
) -> list[JoinPath]:
    """BFS join path discovery between two tables (up to max_hops)."""
    with conn.cursor() as cur:
        cur.execute(
            f"SELECT * FROM cypher('{_GRAPH}', $$ "
            f"MATCH path = (a:Table {{table_id: '{src_table_id}'}})"
            f"  -[:JOIN_KEY*1..{max_hops}]-(b:Table {{table_id: '{tgt_table_id}'}}) "
            f"RETURN path, length(path) AS hops "
            f"ORDER BY hops "
            f"LIMIT 5 "
            f"$$) AS (path agtype, hops agtype)"
        )
        rows = cur.fetchall()

    paths = []
    for row in rows:
        hops = int(json.loads(row[1]))
        paths.append(JoinPath(
            tables=[src_table_id, tgt_table_id],
            join_columns=[],
            reliability_score=0.5,
            hops=hops,
        ))
    return paths


# ── Staleness propagation ────────────────────────────────────────────────────

def propagate_staleness(conn, changed_table_id: str) -> list[str]:
    """Flag all JOIN_KEY edges connected to a changed table. Returns affected table IDs."""
    import datetime
    now_str = datetime.datetime.utcnow().isoformat()
    with conn.cursor() as cur:
        cur.execute(
            f"SELECT * FROM cypher('{_GRAPH}', $$ "
            f"MATCH (t:Table {{table_id: '{changed_table_id}'}})"
            f"  -[:JOIN_KEY]-(neighbour:Table) "
            f"SET t.staleness_status = 'SCHEMA_CHANGED' "
            f"RETURN neighbour.table_id "
            f"$$) AS (table_id agtype)"
        )
        rows = cur.fetchall()
    conn.commit()
    return [json.loads(r[0]) for r in rows]


# ── Context membership ───────────────────────────────────────────────────────

def get_context_tables(conn, context_id: str) -> list[dict]:
    """All tables belonging to a context with their staleness."""
    with conn.cursor() as cur:
        cur.execute(
            f"SELECT * FROM cypher('{_GRAPH}', $$ "
            f"MATCH (t:Table)-[:BELONGS_TO]->(c:Context {{context_id: '{context_id}'}}) "
            f"RETURN t.table_id, t.staleness_status, t.freshness_sla "
            f"$$) AS (table_id agtype, staleness agtype, sla agtype)"
        )
        rows = cur.fetchall()
    return [
        {
            "table_id": json.loads(r[0]),
            "staleness_status": json.loads(r[1]),
            "freshness_sla": json.loads(r[2]) if r[2] else None,
        }
        for r in rows
    ]


def add_table_to_context(conn, table_id: str, context_id: str, primary: bool = False) -> None:
    with conn.cursor() as cur:
        cur.execute(
            f"SELECT * FROM cypher('{_GRAPH}', $$ "
            f"MATCH (t:Table {{table_id: '{table_id}'}}), "
            f"      (c:Context {{context_id: '{context_id}'}}) "
            f"MERGE (t)-[r:BELONGS_TO]->(c) "
            f"SET r.primary = {'true' if primary else 'false'} "
            f"RETURN r "
            f"$$) AS (r agtype)"
        )
    conn.commit()


# ── Convenience wrapper for article generator ────────────────────────────────

class GraphClient:
    """Thin OOP wrapper around the functional graph queries."""

    def __init__(self, db_url: str | None = None):
        import psycopg2
        self._conn = psycopg2.connect(db_url or settings.database_url_sync)
        with self._conn.cursor() as cur:
            cur.execute("LOAD 'age'; SET search_path = ag_catalog, \"$user\", public;")
        self._conn.commit()

    def get_related_tables(self, table_id: str) -> list[dict]:
        try:
            with self._conn.cursor() as cur:
                cur.execute(
                    f"SELECT * FROM cypher('{_GRAPH}', $$ "
                    f"MATCH (src:Table {{table_id: '{table_id}'}})-[:JOIN_KEY]-(tgt:Table) "
                    f"RETURN tgt.table_id, tgt.domain "
                    f"$$) AS (table_id agtype, domain agtype)"
                )
                rows = self._conn.fetchall()
            return [{"table_id": json.loads(r[0]), "description": "", "join_col": "?"} for r in rows]
        except Exception:
            return []

    def get_join_reliability(self, table_id: str) -> list[dict]:
        return []

    def upsert_table_node(self, table_id: str, **props) -> None:
        upsert_table_node(self._conn, table_id, **props)
