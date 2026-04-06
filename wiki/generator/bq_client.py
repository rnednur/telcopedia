"""BigQuery introspection client.

Wraps INFORMATION_SCHEMA queries and sampling so the article generator
has everything it needs to produce accurate wiki articles.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from google.cloud import bigquery
from google.api_core.exceptions import NotFound

log = logging.getLogger(__name__)


@dataclass
class ColumnMeta:
    name: str
    data_type: str
    mode: str           # NULLABLE | REQUIRED | REPEATED
    description: str
    is_partition: bool = False


@dataclass
class ColumnStats:
    name: str
    null_rate: float
    distinct_count: int | None
    min_val: Any | None
    max_val: Any | None
    top_values: list[Any] = field(default_factory=list)   # for low-cardinality columns


@dataclass
class TableMeta:
    table_id: str
    dataset: str
    project: str
    description: str
    columns: list[ColumnMeta]
    row_count: int
    size_bytes: int
    partition_column: str | None
    partition_type: str | None
    date_range: tuple[str, str] | None        # (earliest, latest) partition dates
    freshness_lag_hours: int | None
    column_stats: list[ColumnStats] = field(default_factory=list)

    @property
    def full_table_id(self) -> str:
        return f"{self.project}.{self.dataset}.{self.table_id}"


class BigQueryClient:
    def __init__(self, project: str, dataset: str):
        self.project = project
        self.dataset = dataset
        self._client = bigquery.Client(project=project)

    # ── Schema introspection ─────────────────────────────────────────────────

    def get_table_schema(self, table_id: str) -> list[ColumnMeta]:
        """Fetch column metadata from INFORMATION_SCHEMA.COLUMNS."""
        query = f"""
        SELECT
            column_name,
            data_type,
            is_nullable,
            description
        FROM `{self.project}.{self.dataset}.INFORMATION_SCHEMA.COLUMNS`
        WHERE table_name = @table_id
        ORDER BY ordinal_position
        """
        job_config = bigquery.QueryJobConfig(
            query_parameters=[bigquery.ScalarQueryParameter("table_id", "STRING", table_id)]
        )
        rows = list(self._client.query(query, job_config=job_config).result())
        return [
            ColumnMeta(
                name=r.column_name,
                data_type=r.data_type,
                mode="NULLABLE" if r.is_nullable == "YES" else "REQUIRED",
                description=r.description or "",
            )
            for r in rows
        ]

    def get_partition_info(self, table_id: str) -> tuple[str | None, str | None]:
        """Return (partition_column, partition_type) or (None, None)."""
        query = f"""
        SELECT
            column_name,
            data_type
        FROM `{self.project}.{self.dataset}.INFORMATION_SCHEMA.COLUMNS`
        WHERE table_name = @table_id
          AND is_partitioning_column = 'YES'
        LIMIT 1
        """
        job_config = bigquery.QueryJobConfig(
            query_parameters=[bigquery.ScalarQueryParameter("table_id", "STRING", table_id)]
        )
        rows = list(self._client.query(query, job_config=job_config).result())
        if rows:
            return rows[0].column_name, rows[0].data_type
        return None, None

    def get_table_stats(self, table_id: str) -> dict:
        """Row count, size, and date range from __TABLES__ and partition metadata."""
        query = f"""
        SELECT
            row_count,
            size_bytes
        FROM `{self.project}.{self.dataset}.__TABLES__`
        WHERE table_id = @table_id
        """
        job_config = bigquery.QueryJobConfig(
            query_parameters=[bigquery.ScalarQueryParameter("table_id", "STRING", table_id)]
        )
        rows = list(self._client.query(query, job_config=job_config).result())
        if not rows:
            return {"row_count": 0, "size_bytes": 0}
        return {"row_count": rows[0].row_count, "size_bytes": rows[0].size_bytes}

    def list_tables(self) -> list[str]:
        """All table IDs in the dataset."""
        query = f"""
        SELECT table_name
        FROM `{self.project}.{self.dataset}.INFORMATION_SCHEMA.TABLES`
        WHERE table_type = 'BASE TABLE'
        ORDER BY table_name
        """
        rows = list(self._client.query(query).result())
        return [r.table_name for r in rows]

    # ── Data sampling ────────────────────────────────────────────────────────

    def sample_column_stats(
        self,
        table_id: str,
        columns: list[ColumnMeta],
        n: int = 10_000,
    ) -> list[ColumnStats]:
        """
        Sample up to n rows and compute per-column stats:
        null_rate, distinct_count, min/max, top values (for low-cardinality cols).
        """
        full_id = f"`{self.project}.{self.dataset}.{table_id}`"

        # Build per-column aggregations
        agg_exprs = []
        for col in columns:
            safe = f"`{col.name}`"
            agg_exprs.append(
                f"COUNTIF({safe} IS NULL) / COUNT(*) AS null_rate_{col.name}"
            )
            if col.data_type in ("INT64", "FLOAT64", "NUMERIC", "BIGNUMERIC", "DATE", "TIMESTAMP", "DATETIME"):
                agg_exprs.append(f"MIN({safe}) AS min_{col.name}")
                agg_exprs.append(f"MAX({safe}) AS max_{col.name}")
            if col.data_type in ("STRING", "BYTES"):
                agg_exprs.append(f"APPROX_COUNT_DISTINCT({safe}) AS distinct_{col.name}")

        if not agg_exprs:
            return []

        query = f"""
        SELECT {', '.join(agg_exprs)}
        FROM (SELECT * FROM {full_id} LIMIT {n})
        """
        try:
            rows = list(self._client.query(query).result())
        except Exception as exc:
            log.warning("column stats query failed for %s: %s", table_id, exc)
            return []

        if not rows:
            return []

        row = rows[0]
        stats = []
        for col in columns:
            null_rate = getattr(row, f"null_rate_{col.name}", 0.0) or 0.0
            min_val = getattr(row, f"min_{col.name}", None)
            max_val = getattr(row, f"max_{col.name}", None)
            distinct = getattr(row, f"distinct_{col.name}", None)
            stats.append(
                ColumnStats(
                    name=col.name,
                    null_rate=float(null_rate),
                    distinct_count=int(distinct) if distinct is not None else None,
                    min_val=str(min_val) if min_val is not None else None,
                    max_val=str(max_val) if max_val is not None else None,
                )
            )
        return stats

    # ── Schema diff (staleness detection) ───────────────────────────────────

    def get_schema_snapshot(self, table_id: str) -> list[dict]:
        """Return column list as a serialisable list of dicts."""
        cols = self.get_table_schema(table_id)
        return [{"name": c.name, "type": c.data_type, "mode": c.mode, "description": c.description}
                for c in cols]

    def diff_schemas(
        self,
        old_snapshot: list[dict],
        new_snapshot: list[dict],
    ) -> dict:
        """Return added, removed, and changed columns between two snapshots."""
        old = {c["name"]: c for c in old_snapshot}
        new = {c["name"]: c for c in new_snapshot}
        added = [c for name, c in new.items() if name not in old]
        removed = [c for name, c in old.items() if name not in new]
        changed = [
            {"name": name, "old": old[name], "new": new[name]}
            for name in old
            if name in new and old[name] != new[name]
        ]
        return {"added": added, "removed": removed, "changed": changed, "has_changes": bool(added or removed or changed)}

    # ── Full table metadata fetch ────────────────────────────────────────────

    def get_table_meta(self, table_id: str, sample_rows: int = 10_000) -> TableMeta:
        """Fetch all metadata for a table in one call."""
        columns = self.get_table_schema(table_id)
        stats = self.get_table_stats(table_id)
        partition_col, partition_type = self.get_partition_info(table_id)
        col_stats = self.sample_column_stats(table_id, columns, n=sample_rows)

        # Fetch table description
        try:
            bq_table = self._client.get_table(f"{self.project}.{self.dataset}.{table_id}")
            description = bq_table.description or ""
        except NotFound:
            description = ""

        # Mark partition column
        if partition_col:
            for col in columns:
                if col.name == partition_col:
                    col.is_partition = True

        return TableMeta(
            table_id=table_id,
            dataset=self.dataset,
            project=self.project,
            description=description,
            columns=columns,
            row_count=stats["row_count"],
            size_bytes=stats["size_bytes"],
            partition_column=partition_col,
            partition_type=partition_type,
            date_range=None,        # populated separately if needed
            freshness_lag_hours=None,
            column_stats=col_stats,
        )
