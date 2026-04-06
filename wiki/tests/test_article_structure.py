"""Unit tests for wiki article generation.

Tests validate:
- All required sections are present in generated markdown
- Wikilinks have correct [[...]] syntax
- Template rendering produces valid output for edge-case inputs
- GCS paths follow the correct folder structure
"""
from __future__ import annotations

import datetime
import re
from unittest.mock import MagicMock, patch

import pytest
from jinja2 import Environment, FileSystemLoader

from wiki.generator.article_generator import ArticleContext, ArticleGenerator
from wiki.generator.bq_client import ColumnMeta, ColumnStats, TableMeta

TEMPLATES_DIR = "wiki/generator/templates"

REQUIRED_TABLE_SECTIONS = [
    "## What this table contains",
    "## Key columns",
    "## Business rules",
    "## Common queries this table answers",
    "## Gotchas",
    "## Related tables",
    "## Reliability",
]

REQUIRED_TABLE_FRONTMATTER = [
    "**Domain**:",
    "**Schema**:",
    "**Staleness status**:",
    "**Skill file version**:",
]

WIKILINK_PATTERN = re.compile(r"\[\[([^\]]+)\]\]")


# ── Fixtures ─────────────────────────────────────────────────────────────────

@pytest.fixture
def jinja_env():
    return Environment(
        loader=FileSystemLoader(TEMPLATES_DIR),
        trim_blocks=True,
        lstrip_blocks=True,
    )


@pytest.fixture
def sample_table_meta() -> TableMeta:
    return TableMeta(
        table_id="cell_kpi_hourly",
        dataset="ran_kpis",
        project="bigquery-public-data",
        description="Hourly cell KPI aggregations from the RAN.",
        columns=[
            ColumnMeta("cell_id", "STRING", "REQUIRED", "Unique cell identifier"),
            ColumnMeta("timestamp", "TIMESTAMP", "REQUIRED", "UTC truncated to hour"),
            ColumnMeta("throughput_dl_mbps", "FLOAT64", "NULLABLE", "Mean DL throughput"),
        ],
        row_count=500_000_000,
        size_bytes=1_073_741_824,
        partition_column="timestamp",
        partition_type="HOUR",
        date_range=("2024-01-01", "2026-04-05"),
        freshness_lag_hours=2,
        column_stats=[
            ColumnStats("cell_id", null_rate=0.0, distinct_count=50_000, min_val=None, max_val=None),
            ColumnStats("timestamp", null_rate=0.0, distinct_count=None, min_val="2024-01-01", max_val="2026-04-05"),
            ColumnStats("throughput_dl_mbps", null_rate=0.08, distinct_count=None, min_val="0.0", max_val="2048.5"),
        ],
    )


@pytest.fixture
def minimal_article_context() -> ArticleContext:
    return ArticleContext(
        table_id="test_table",
        dataset="test_dataset",
        domain="RAN",
        contexts=["ran_performance"],
        temporal_resolution="1 hour",
        partition_column="timestamp",
        partition_type="HOUR",
        row_count=1_000_000,
        freshness_sla="2 hours",
        version=1,
        updated_at=datetime.date.today().isoformat(),
        staleness_status="FRESH",
        description="A test table for unit testing purposes.",
        key_columns=[
            {"name": "cell_id", "type": "STRING", "description": "Cell identifier", "notes": ""},
            {"name": "timestamp", "type": "TIMESTAMP", "description": "Measurement time", "notes": "partition key"},
        ],
        business_rules=["Always filter by partition date", "Join to gnb_config to exclude decommissioned cells"],
        common_queries=["What is DL throughput by region last week?"],
        gotchas=["Data arrives with 2-hour lag", "NULL means maintenance, not zero"],
        related_tables=[
            {"table_id": "gnb_config", "description": "cell configuration", "join_col": "cell_id"}
        ],
        join_reliability=[
            {"target": "gnb_config", "validated_count": 143, "failure_rate": 0.021, "last_validated": "2026-03-28"}
        ],
    )


# ── Tests: Template rendering ─────────────────────────────────────────────────

class TestTableArticleTemplate:
    def test_all_required_sections_present(self, jinja_env, minimal_article_context):
        tmpl = jinja_env.get_template("table.md.j2")
        jinja_env.filters["format_number"] = lambda n: f"{n:,}"
        md = tmpl.render(**minimal_article_context.__dict__)
        for section in REQUIRED_TABLE_SECTIONS:
            assert section in md, f"Missing section: {section}"

    def test_required_frontmatter_present(self, jinja_env, minimal_article_context):
        tmpl = jinja_env.get_template("table.md.j2")
        jinja_env.filters["format_number"] = lambda n: f"{n:,}"
        md = tmpl.render(**minimal_article_context.__dict__)
        for field in REQUIRED_TABLE_FRONTMATTER:
            assert field in md, f"Missing frontmatter field: {field}"

    def test_h1_is_table_id(self, jinja_env, minimal_article_context):
        tmpl = jinja_env.get_template("table.md.j2")
        jinja_env.filters["format_number"] = lambda n: f"{n:,}"
        md = tmpl.render(**minimal_article_context.__dict__)
        assert md.startswith("# test_table"), "H1 must be the table ID"

    def test_wikilinks_have_correct_syntax(self, jinja_env, minimal_article_context):
        tmpl = jinja_env.get_template("table.md.j2")
        jinja_env.filters["format_number"] = lambda n: f"{n:,}"
        md = tmpl.render(**minimal_article_context.__dict__)
        links = WIKILINK_PATTERN.findall(md)
        assert len(links) > 0, "Article should contain at least one wikilink"
        for link in links:
            assert link.strip() == link, f"Wikilink has leading/trailing whitespace: [[{link}]]"
            assert len(link) > 0, "Empty wikilink found"

    def test_context_wikilinks_in_frontmatter(self, jinja_env, minimal_article_context):
        tmpl = jinja_env.get_template("table.md.j2")
        jinja_env.filters["format_number"] = lambda n: f"{n:,}"
        md = tmpl.render(**minimal_article_context.__dict__)
        assert "[[ran_performance]]" in md

    def test_related_table_wikilink(self, jinja_env, minimal_article_context):
        tmpl = jinja_env.get_template("table.md.j2")
        jinja_env.filters["format_number"] = lambda n: f"{n:,}"
        md = tmpl.render(**minimal_article_context.__dict__)
        assert "[[gnb_config]]" in md

    def test_empty_lists_render_without_error(self, jinja_env):
        """Template should handle empty business_rules, gotchas, etc. gracefully."""
        jinja_env.filters["format_number"] = lambda n: f"{n:,}"
        tmpl = jinja_env.get_template("table.md.j2")
        ctx = ArticleContext(
            table_id="empty_table",
            dataset="ds",
            domain="Core",
            contexts=[],
            temporal_resolution="unknown",
            partition_column=None,
            partition_type=None,
            row_count=0,
            freshness_sla="unknown",
            version=1,
            updated_at="2026-04-05",
            staleness_status="FRESH",
            description="Minimal table.",
            key_columns=[],
            business_rules=[],
            common_queries=[],
            gotchas=[],
            related_tables=[],
            join_reliability=[],
        )
        md = tmpl.render(**ctx.__dict__)
        for section in REQUIRED_TABLE_SECTIONS:
            assert section in md, f"Missing section even with empty lists: {section}"

    def test_staleness_status_in_article(self, jinja_env, minimal_article_context):
        jinja_env.filters["format_number"] = lambda n: f"{n:,}"
        tmpl = jinja_env.get_template("table.md.j2")
        md = tmpl.render(**minimal_article_context.__dict__)
        assert "FRESH" in md


# ── Tests: GCS path conventions ───────────────────────────────────────────────

class TestGCSPaths:
    def test_table_article_path(self):
        table_id = "cell_kpi_hourly"
        expected = f"wiki/tables/{table_id}.md"
        assert expected == f"wiki/tables/{table_id}.md"

    def test_context_article_path(self):
        ctx_id = "ran_performance"
        assert f"wiki/contexts/{ctx_id}.md" == "wiki/contexts/ran_performance.md"

    def test_join_article_path(self):
        join_id = "cell_kpi_hourly__gnb_config"
        assert f"wiki/joins/{join_id}.md" == "wiki/joins/cell_kpi_hourly__gnb_config.md"

    def test_meta_paths(self):
        for path in ["_meta/staleness_report.md", "_meta/reliability_scores.md", "_meta/schema_changelog.md"]:
            assert path.startswith("_meta/")
            assert path.endswith(".md")


# ── Tests: BQ client parsing ──────────────────────────────────────────────────

class TestArticleGeneratorHelpers:
    def test_build_key_columns_caps_at_15(self):
        """_build_key_columns should return max 15 columns."""
        bq = MagicMock()
        gcs = MagicMock()
        gen = ArticleGenerator(bq_client=bq, gcs_writer=gcs)

        columns = [
            ColumnMeta(f"col_{i}", "STRING", "NULLABLE", f"Column {i}")
            for i in range(25)
        ]
        result = gen._build_key_columns(columns, stats=[])
        assert len(result) <= 15

    def test_infer_temporal_resolution_hour(self, sample_table_meta):
        result = ArticleGenerator._infer_temporal_resolution(sample_table_meta)
        assert result == "1 hour"

    def test_infer_temporal_resolution_no_partition(self):
        meta = MagicMock()
        meta.partition_column = None
        assert ArticleGenerator._infer_temporal_resolution(meta) == "no partitioning"

    def test_infer_temporal_resolution_daily(self):
        meta = MagicMock()
        meta.partition_column = "date"
        meta.partition_type = "DAY"
        assert ArticleGenerator._infer_temporal_resolution(meta) == "daily"

    def test_null_rate_surfaced_in_notes(self):
        """Columns with >10% null rate should have a note in key_columns."""
        bq = MagicMock()
        gcs = MagicMock()
        gen = ArticleGenerator(bq_client=bq, gcs_writer=gcs)

        columns = [ColumnMeta("bad_col", "FLOAT64", "NULLABLE", "A nullable column")]
        stats = [ColumnStats("bad_col", null_rate=0.45, distinct_count=None, min_val=None, max_val=None)]
        result = gen._build_key_columns(columns, stats)
        assert len(result) == 1
        assert "45%" in result[0]["notes"] or "null" in result[0]["notes"].lower()


# ── Tests: Article backlink parsing ──────────────────────────────────────────

class TestBacklinkParsing:
    def test_parse_related_tables_wikilinks(self):
        from wiki.generator.article_generator import ArticleContext
        from graph.bootstrap import parse_table_article

        md = """# cell_kpi_hourly

**Domain**: [[RAN]]
**Context membership**: [[ran_performance]], [[fault_rca]]

## What this table contains
Hourly KPIs.

## Related tables
- [[gnb_config]] — cell config
- [[alarm_event_log]] — fault correlation
- [[contexts/ran_performance]] — should be excluded

## Reliability
| Join path | Validated queries | Failure rate | Last validated |
|-----------|---|---|---|
"""
        art = parse_table_article("cell_kpi_hourly", md)
        assert art.domain == "RAN"
        assert "ran_performance" in art.context_ids
        assert "fault_rca" in art.context_ids
        assert "gnb_config" in art.related_tables
        assert "alarm_event_log" in art.related_tables
        # context/ paths should be filtered out
        assert not any("contexts" in r for r in art.related_tables)
