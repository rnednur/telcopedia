# Telcopedia — Build Plan
> Derived from `Telcopedia_Architecture.docx` v1.0 | April 2026

---

## System Overview

Telcopedia is a wiki-graph knowledge framework that gives a text2sql data agent a structured, backlinked encyclopedia of telecom network tables — replacing flat RAG retrieval with agent-navigable markdown articles, a property graph, and three MCP servers.

**Three pillars:**
- **Wiki Layer** — Markdown articles per table/column/concept/domain/join stored in GCS
- **Graph Layer** — AlloyDB + Apache AGE property graph encoding joins, derivation chains, staleness
- **Agent Interface** — 3 MCP servers (Metadata Generation, Context Management, Asset Search)

**Target outcomes:**
| Metric | Target | Baseline (flat RAG) |
|--------|--------|---------------------|
| Table recall @5 | > 90% | ~65% |
| Join path accuracy | > 85% | Not measured |
| SQL execution success | > 95% | ~80% |
| Result correctness | > 80% | ~55% |
| `assemble_sql_context` P95 latency | < 3s | N/A |

---

## Repository Structure

```
telcopedia/
├── infra/                        # Terraform for GCP resources
│   ├── alloydb.tf
│   ├── gcs.tf
│   ├── cloud_run.tf
│   └── iam.tf
│
├── wiki/                         # Article generator
│   ├── generator/
│   │   ├── article_generator.py  # Core generation logic
│   │   ├── bq_client.py          # BigQuery introspection
│   │   ├── templates/
│   │   │   ├── table.md.j2
│   │   │   ├── column.md.j2
│   │   │   ├── context.md.j2
│   │   │   ├── concept.md.j2
│   │   │   ├── domain.md.j2
│   │   │   └── join.md.j2
│   │   └── index_builder.py      # Maintains index.md files
│   └── tests/
│       └── test_article_structure.py
│
├── graph/                        # Graph bootstrap & queries
│   ├── schema.sql                # AGE node/edge DDL
│   ├── bootstrap.py              # Parse wikis → seed graph
│   ├── queries.py                # Cypher query library
│   ├── staleness.py              # Staleness propagation
│   └── tests/
│       └── test_graph_queries.py
│
├── mcp/
│   ├── metadata/                 # MCP-1: Metadata Generation
│   │   ├── main.py
│   │   ├── tools.py
│   │   └── Dockerfile
│   ├── context/                  # MCP-2: Context Management
│   │   ├── main.py
│   │   ├── tools.py
│   │   ├── inference.py
│   │   └── Dockerfile
│   └── search/                   # MCP-3: Asset Search
│       ├── main.py
│       ├── tools.py
│       ├── hybrid_search.py
│       ├── rrf.py
│       └── Dockerfile
│
├── feedback/                     # Feedback loop
│   ├── reliability.py
│   ├── staleness_cron.py
│   └── meta_generator.py        # _meta/ report generation
│
├── benchmark/                    # Evaluation framework
│   ├── golden_dataset.json
│   ├── runner.py
│   └── metrics.py
│
├── explorer/                     # Phase 6: React UI
│   ├── src/
│   │   ├── components/
│   │   │   ├── GraphExplorer.tsx
│   │   │   ├── TableBrowser.tsx
│   │   │   ├── ContextManager.tsx
│   │   │   ├── JoinValidator.tsx
│   │   │   ├── StalenessDashboard.tsx
│   │   │   └── QueryLab.tsx
│   │   └── App.tsx
│   └── package.json
│
└── tests/
    └── integration/
        └── test_e2e_query.py
```

---

## Phase 0 — Infrastructure Provisioning

**Done when:** All GCP resources exist, healthy, and reachable from local dev.

### 0.1 GCS Bucket
- Create versioned GCS bucket: `{project}-telcopedia`
- Enable object versioning
- Create folder structure: `tables/`, `contexts/`, `domains/`, `concepts/`, `joins/`, `_meta/`
- IAM: Cloud Run service accounts get `storage.objectAdmin`

### 0.2 AlloyDB Cluster
- Provision AlloyDB cluster (primary instance, 2 vCPU / 16 GB minimum)
- Enable extensions:
  ```sql
  CREATE EXTENSION IF NOT EXISTS age;        -- Apache AGE graph
  CREATE EXTENSION IF NOT EXISTS vector;     -- pgvector
  CREATE EXTENSION IF NOT EXISTS pg_trgm;    -- BM25 / full-text search
  ```
- Create database `telcopedia`
- Store connection string in Secret Manager

### 0.3 Service Accounts & IAM
- `telcopedia-mcp@` — BigQuery read, GCS read/write, AlloyDB connect
- `telcopedia-cron@` — BigQuery read, GCS write (staleness cron)
- `telcopedia-explorer@` — AlloyDB connect (read-only), GCS read

### 0.4 Artifact Registry
- Create Docker repository: `{region}-docker.pkg.dev/{project}/telcopedia`

### 0.5 Secrets
Store in Secret Manager:
- `alloydb-connection-string`
- `bq-project-id`
- `gcs-bucket-name`
- `vertex-api-key` (or use workload identity)
- `openrouter-api-key` (fallback LLM)

---

## Phase 1 — Wiki Article Generation

**Done when:** 50 sample tables have valid wiki articles in GCS; `index.md` is navigable.

### 1.1 BigQuery Introspection Client (`bq_client.py`)

```python
# Methods to implement:
get_table_schema(table_id, dataset)
  → columns: [{name, type, description, mode}]

get_partition_stats(table_id, dataset)
  → {row_count, date_range, partition_column, freshness_lag_hours}

sample_rows(table_id, dataset, n=10_000)
  → DataFrame for value range / null rate / enum inference

get_information_schema(dataset)
  → All tables with descriptions
```

### 1.2 Jinja2 Article Templates

Implement all 6 templates matching the spec in Section 3:

| Template | File | Key dynamic sections |
|----------|------|----------------------|
| Table | `table.md.j2` | Schema, business rules, gotchas, related tables, reliability |
| Column | `column.md.j2` | Type, range, null semantics, join targets |
| Context | `context.md.j2` | Member tables, primary questions, recommended joins |
| Concept | `concept.md.j2` | Definition, formula, source tables |
| Domain | `domain.md.j2` | Sub-domains, key tables, contacts |
| Join | `join.md.j2` | Tables, join columns, cardinality, reliability score |

### 1.3 Article Generator (`article_generator.py`)

Implement the 9-step pipeline per table:
1. `INFORMATION_SCHEMA` → column names, types, descriptions
2. Sample 10K rows → infer value ranges, null rates, enum values
3. Query partition stats → row count, date range, freshness
4. LLM pass (Claude Sonnet on Vertex AI) → generate `What this table contains` + `Gotchas`
5. Cross-reference graph → find existing JOIN_KEY edges → populate Related tables
6. Render markdown via Jinja2 template (table.md.j2)
7. Write to GCS: `gs://{bucket}/wiki/tables/{table_id}.md`
8. Upsert `:Table` node in graph with `wiki_path` and metadata
9. Embed article → upsert into pgvector index with `graph_node_id` as metadata

LLM prompt structure:
```
System: You are a telecom data analyst documenting a BigQuery table.
User: Table schema: {schema}
      Sample data statistics: {stats}
      Existing description: {bq_description}

      Generate:
      1. "What this table contains" — 2-4 sentences for a data analyst
      2. "Gotchas" — 3-5 bullet points about data quirks, lag, nulls, format changes

      Output as JSON: {"description": "...", "gotchas": ["...", "..."]}
```

### 1.4 Index Builder (`index_builder.py`)

Maintain these index files automatically after every article write:
- `index.md` — master entry point (Section 6.1 format)
- `tables/index.md` — all tables grouped by domain/context
- `contexts/index.md` — all contexts grouped by domain
- `concepts/index.md` — all concepts
- `_meta/staleness_report.md` — auto-generated daily

### 1.5 Unit Tests

```python
test_table_article_has_required_sections()  # all 8 H2 sections present
test_wikilinks_are_valid()                  # [[links]] resolve to existing articles
test_gcs_write_path()                       # correct folder structure
test_index_updated_after_generation()       # index.md contains new table
```

---

## Phase 2 — Graph Bootstrap

**Done when:** Graph has nodes for all 50 tables; join path BFS query returns correct results for known joins.

### 2.1 AGE Schema (`schema.sql`)

```sql
-- Node labels and property indexes
SELECT create_vlabel('telcopedia', 'Table');
SELECT create_vlabel('telcopedia', 'Column');
SELECT create_vlabel('telcopedia', 'Context');
SELECT create_vlabel('telcopedia', 'Concept');
SELECT create_vlabel('telcopedia', 'Domain');

-- Edge labels
SELECT create_elabel('telcopedia', 'JOIN_KEY');
SELECT create_elabel('telcopedia', 'BELONGS_TO');
SELECT create_elabel('telcopedia', 'IN_DOMAIN');
SELECT create_elabel('telcopedia', 'DERIVED_FROM');
SELECT create_elabel('telcopedia', 'CORRELATED_WITH');
SELECT create_elabel('telcopedia', 'SUPERSEDES');

-- pgvector table for article embeddings
CREATE TABLE wiki_embeddings (
  node_id TEXT PRIMARY KEY,
  node_type TEXT,  -- Table, Column, Context, Concept
  article_text TEXT,
  embedding vector(768),  -- text-embedding-004 dim
  context_ids TEXT[],     -- for filtered search
  updated_at TIMESTAMPTZ DEFAULT now()
);
CREATE INDEX ON wiki_embeddings USING ivfflat (embedding vector_cosine_ops);

-- BM25 full-text search
ALTER TABLE wiki_embeddings ADD COLUMN article_tsv tsvector
  GENERATED ALWAYS AS (to_tsvector('english', article_text)) STORED;
CREATE INDEX ON wiki_embeddings USING gin(article_tsv);
```

### 2.2 Bootstrap Script (`bootstrap.py`)

Parse all wiki articles in GCS → extract backlinks → seed graph:

1. Walk `gs://{bucket}/wiki/tables/*.md`
2. Parse frontmatter → create `:Table` nodes
3. Parse `## Related tables` section → extract `[[table_name]]` backlinks
4. Create `:Column` nodes from `## Key columns` tables
5. Create `JOIN_KEY` edges from backlinks (initial `reliability_score=0.5`, `validated_count=0`)
6. Create `IN_DOMAIN` edges from `**Domain**:` frontmatter field
7. Parse `contexts/` → create `:Context` nodes + `BELONGS_TO` edges

### 2.3 Graph Query Library (`queries.py`)

Implement all queries from Section 4.3:

```python
find_join_paths(src_table_id, tgt_table_id, max_hops=3) → List[Path]
get_context_tables(context_id) → List[{table_id, staleness, sla}]
propagate_staleness(changed_table_id) → List[affected_table_ids]
get_table_node(table_id) → TableNode
upsert_table_node(table_id, **properties) → None
upsert_join_edge(src_col, tgt_col, **properties) → None
update_reliability_score(src_col, tgt_col, delta) → float
```

### 2.4 Staleness Propagation (`staleness.py`)

```python
detect_schema_change(table_id) → SchemaDiff
  # Compare current INFORMATION_SCHEMA against stored schema snapshot
  # Returns: {added_cols, removed_cols, type_changes}

propagate_staleness(table_id, schema_diff) → None
  # 1. Set :Table node staleness_status = SCHEMA_CHANGED
  # 2. Set staleness_flag=true on all JOIN_KEY edges for this table
  # 3. Write STALE banner to all affected join articles in GCS
  # 4. Update _meta/staleness_report.md
  # 5. Update _meta/schema_changelog.md
```

### 2.5 Tests

```python
test_join_path_bfs_known_pair()        # cell_kpi_hourly → gnb_config
test_context_membership_query()        # ran_performance has 47 tables
test_staleness_propagates_to_edges()   # schema change → JOIN_KEY flagged
test_orphan_node_detection()           # no :Table without :Domain
```

---

## Phase 3 — MCP Servers

**Done when:** Text2sql agent using only MCP-3 produces correct SQL for 5 known test queries.

All servers: Python 3.12, FastAPI, deployed on Cloud Run (min-instances=1, concurrency=80).

### 3.1 MCP-1: Metadata Generation Server

**Base URL:** `https://mcp-metadata-{hash}.run.app`

| Tool | Endpoint | Implementation notes |
|------|----------|----------------------|
| `generate_table_article` | POST `/tools/generate_table_article` | Runs full 9-step pipeline from Phase 1.3 |
| `refresh_stale_articles` | POST `/tools/refresh_stale_articles` | Queries graph for stale articles, batch-regenerates |
| `extract_concepts` | POST `/tools/extract_concepts` | LLM extracts KPI names → creates `:Concept` nodes |
| `detect_schema_changes` | POST `/tools/detect_schema_changes` | Polls BigQuery INFORMATION_SCHEMA diff |
| `validate_join_key` | POST `/tools/validate_join_key` | Runs cardinality query on actual data, updates graph edge |

`validate_join_key` query pattern:
```sql
SELECT
  COUNT(*) as total_rows,
  COUNT(DISTINCT src.{src_col}) as distinct_src,
  COUNT(DISTINCT tgt.{tgt_col}) as distinct_tgt,
  COUNTIF(tgt.{tgt_col} IS NULL) as unmatched_count
FROM `{src_table}` src
LEFT JOIN `{tgt_table}` tgt ON src.{src_col} = tgt.{tgt_col}
LIMIT 1000000
```

### 3.2 MCP-2: Context Management Server

**Base URL:** `https://mcp-context-{hash}.run.app`

| Tool | Endpoint | Implementation notes |
|------|----------|----------------------|
| `create_context` | POST `/tools/create_context` | Creates `:Context` node, `BELONGS_TO` edges, writes context article |
| `infer_context_from_query` | POST `/tools/infer_context_from_query` | Two-stage entity extraction → graph lookup |
| `get_context_profile` | GET `/tools/get_context_profile` | Returns article + member tables + graph subgraph |
| `add_table_to_context` | POST `/tools/add_table_to_context` | Creates edge, updates context article |
| `list_contexts` | GET `/tools/list_contexts` | All contexts with member counts |

Context inference (`inference.py`):
```python
def infer_context_from_query(nl_query: str, top_k: int = 3):
    # Stage 1: Entity extraction
    entities = llm_extract(nl_query, prompt=ENTITY_EXTRACTION_PROMPT)
    # → {domain_signals: ["RAN"], metrics: ["throughput"],
    #    table_nouns: ["cell"], time_refs: ["last week"]}

    # Stage 2: Graph lookup
    # Match entities → Concept/Domain nodes → connected Context nodes
    # Score by overlap (entity_match_count / context_table_count)
    contexts = graph.match_entities_to_contexts(entities)
    return sorted(contexts, key=lambda c: c.score, reverse=True)[:top_k]
```

### 3.3 MCP-3: Asset Search Server

**Base URL:** `https://mcp-search-{hash}.run.app`

| Tool | Endpoint | Implementation notes |
|------|----------|----------------------|
| `search_assets` | POST `/tools/search_assets` | Full hybrid search pipeline (below) |
| `get_join_paths` | POST `/tools/get_join_paths` | BFS on graph, returns paths with reliability scores |
| `assemble_sql_context` | POST `/tools/assemble_sql_context` | Orchestrates search + join + business rules assembly |
| `get_table_article` | GET `/tools/get_table_article` | Reads GCS article, returns markdown |
| `record_query_feedback` | POST `/tools/record_query_feedback` | Updates reliability scores, logs to feedback store |

Hybrid search (`hybrid_search.py`):
```python
def search_assets(query, context_ids, top_k=10):
    # 1. Embed query (Vertex text-embedding-004)
    q_vec = embed(query)

    # 2. BM25 full-text search (pgvector table, tsvector column)
    bm25 = pg_fts(query, filter_context_ids=context_ids, limit=20)

    # 3. Vector cosine search (pgvector)
    vec = pgvector_search(q_vec, filter_context_ids=context_ids, limit=20)

    # 4. RRF fusion (k=60)
    fused = rrf_fusion(bm25, vec, k=60)

    # 5. Graph expansion: fetch JOIN_KEY neighbours for top-5
    expanded = []
    for result in fused[:5]:
        neighbours = graph.get_join_neighbours(result.node_id, max_hops=2)
        expanded.extend(neighbours)

    # 6. Re-rank by (rrf_score × 0.7) + (reliability_score × 0.3)
    all_results = rerank(fused + expanded, reliability_weight=0.3)
    return all_results[:top_k]
```

`assemble_sql_context` output schema:
```json
{
  "query": "...",
  "inferred_contexts": ["ran_performance"],
  "tables": [
    {
      "table_id": "cell_kpi_hourly",
      "wiki_article": "# cell_kpi_hourly\n...",
      "relevance_score": 0.94
    }
  ],
  "join_paths": [
    {
      "path": ["cell_kpi_hourly", "gnb_config"],
      "join_columns": [["cell_id", "cell_id"]],
      "reliability_score": 0.978,
      "hops": 1
    }
  ],
  "business_rules": ["Always filter decommissioned sites via gnb_config.status"],
  "context_payload_tokens": 3420
}
```

### 3.4 Deployment

Each MCP server gets a `Dockerfile`:
```dockerfile
FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8080"]
```

Cloud Run config:
- `--min-instances=1` (keep warm)
- `--memory=2Gi`
- `--concurrency=80`
- `--service-account=telcopedia-mcp@`
- Secrets mounted from Secret Manager

### 3.5 Integration Tests

```python
test_end_to_end_ran_throughput_query()
  # NL: "What is DL throughput by region last week?"
  # Assert: returns cell_kpi_hourly + gnb_config, join path present

test_end_to_end_fault_rca_query()
  # NL: "Show cells with alarm events in the last 24 hours"
  # Assert: returns alarm_event_log, correct join to cell_kpi_hourly

test_context_inferred_without_hint()
  # Submit query with no context_ids
  # Assert: infer_context returns ran_performance with score > 0.7
```

---

## Phase 4 — Feedback Loop

**Done when:** Reliability scores update after feedback; stale articles flagged within 24h of schema change.

### 4.1 Feedback Pipeline (`reliability.py`)

`record_query_feedback` triggers:

| Signal | Graph update | Wiki update |
|--------|-------------|-------------|
| SQL executed successfully | `JOIN_KEY.reliability_score += 1/validated_count`, `validated_count++` | None |
| User flags wrong result | Failure mode tagged on edges; score adjusted | Gotchas updated if pattern repeats ≥ 3× |
| Corrected SQL provided | New `JOIN_KEY` or `DERIVED_FROM` edge created if missing | New example added to Common queries |
| Schema change detected | `SUPERSEDES` edge created; staleness cascades | Article versioned (v+1), `STALE` banner added |

Score update formula:
```python
# Wilson score lower bound (conservative reliability estimate)
def update_reliability(validated_count, failure_count):
    n = validated_count + failure_count
    p = validated_count / n
    z = 1.96  # 95% confidence
    lower = (p + z²/(2n) - z * sqrt((p*(1-p) + z²/(4n))/n)) / (1 + z²/n)
    return lower
```

### 4.2 Staleness Detection Cron (`staleness_cron.py`)

Scheduled via Cloud Scheduler (daily 02:00 UTC):
1. For each table in graph, call `detect_schema_changes(table_id)`
2. If diff found: `propagate_staleness(table_id, diff)`
3. Regenerate `_meta/staleness_report.md`
4. Regenerate `_meta/schema_changelog.md`
5. Regenerate `_meta/reliability_scores.md` (join leaderboard)

Also triggered via BigQuery DDL audit log webhook (Pub/Sub → Cloud Run).

### 4.3 Meta Report Generator (`meta_generator.py`)

```python
generate_staleness_report() → writes _meta/staleness_report.md
  # Table of all articles with staleness_status != FRESH
  # Columns: table_id, staleness_status, flagged_at, affected_joins

generate_reliability_leaderboard() → writes _meta/reliability_scores.md
  # Top 20 and bottom 20 join paths by reliability score
  # Columns: join_path, validated_count, failure_rate, last_validated

generate_schema_changelog() → writes _meta/schema_changelog.md
  # Append-only log of schema changes with SUPERSEDES edges
```

### 4.4 Benchmark Runner (`benchmark/runner.py`)

```python
# Run against golden_dataset.json (100 NL→SQL→result triples)
def run_benchmark(golden_path, mcp_search_url):
    results = []
    for example in load_golden(golden_path):
        payload = assemble_sql_context(example.nl_query, example.context_ids)
        sql = agent_generate_sql(payload)  # LLM call
        result = bq_execute(sql)
        results.append({
            "table_recall_at_5": recall_at_5(payload.tables, example.gold_tables),
            "join_path_accuracy": join_accuracy(payload.join_paths, example.gold_joins),
            "sql_execution_success": result.success,
            "result_correctness": compare_results(result.data, example.gold_result)
        })
    return aggregate_metrics(results)
```

---

## Phase 5 — Scale to Full Dataset

**Done when:** All 1,000+ tables have wiki articles; end-to-end latency P95 < 3s.

### 5.1 Parallel Article Generation

Use Cloud Run Jobs (not services) for batch generation:
```python
# Job: process N tables in parallel workers
# Parallelism: 50 concurrent Cloud Run tasks
# Each task: process ceil(total_tables / 50) tables
# Estimated: 1,000 tables × ~30s each / 50 workers ≈ 10 minutes
```

### 5.2 Graph Validation

Run after bulk generation:
```python
validate_no_orphan_nodes()      # Every :Table has :Domain + ≥1 :Context
validate_no_missing_join_keys() # Every backlink in wiki has a JOIN_KEY edge
validate_domain_coverage()      # All tables assigned to RAN/Core/Transport
report_disconnected_subgraphs() # Find table clusters with no join paths
```

### 5.3 Hybrid Search Tuning

Tune BM25/vector weights for telecom jargon:
- Add custom dictionary for telecom abbreviations (RAN, AMF, gNB, HSS, MME, etc.)
- Test recall on golden dataset with weight sweeps: `(bm25=0.3, vec=0.7)`, `(0.5, 0.5)`, `(0.7, 0.3)`
- Adjust RRF `reliability_weight` (default 0.3) based on benchmark results

### 5.4 Load Test

Target: 100 concurrent `assemble_sql_context` calls, P95 < 3s
- Use `locust` or `k6` against Cloud Run endpoints
- If latency exceeds target: add AlloyDB read replicas, add pgvector IVFFlat index nprobe tuning

### 5.5 Human Curation

Domain expert review protocol:
- 10 articles per context reviewed (total: ~5 contexts × 10 = 50 articles)
- Focus: Gotchas accuracy, Business rules completeness, Related tables correctness
- Reviewers use Explorer UI (Phase 6) or direct GCS edit

---

## Phase 6 — Explorer UI

**Done when:** Domain experts can browse, curate, and correct the graph without touching code.

> Build only after Phases 1–3 are validated.

### 6.1 Tech Stack
- React 18 + TypeScript
- D3.js v7 (graph visualization)
- Tailwind CSS + Radix UI (components)
- TanStack Query v5 (data fetching)
- Deployed: Cloud Run, behind IAP (internal only)

### 6.2 Views

**Graph Explorer**
- D3 force-directed graph: nodes = tables, edges = join paths
- Node color by domain (RAN=blue, Core=green, Transport=orange)
- Edge thickness = reliability_score
- Click node → wiki article sidebar
- Filter by context, domain, staleness status

**Table Browser**
- Searchable, filterable list of all table articles
- Filters: domain, context, staleness status, reliability score range
- Click row → full wiki article view with edit capability

**Context Manager**
- Drag-and-drop interface for table → context assignment
- Calls `add_table_to_context` MCP-2 tool on drop
- Shows current BELONGS_TO edges visually

**Join Validator**
- Queue of joins where `reliability_score < 0.8`
- Expert actions: Confirm (score += bonus), Reject (edge deleted), Annotate (add note)
- Calls `record_query_feedback` MCP-3 tool

**Staleness Dashboard**
- Renders `_meta/staleness_report.md` as interactive table
- Click stale article → trigger `generate_table_article(force_refresh=True)`
- Shows schema changelog from `_meta/schema_changelog.md`

**Query Lab**
- Input: natural language query + optional context selector
- Shows step-by-step: context inferred → articles retrieved → join path → SQL generated
- Execute SQL button → shows result set
- Feedback buttons: Correct / Wrong → calls `record_query_feedback`

---

## Dependency Order (Critical Path)

```
Phase 0 (Infra)
    │
    ├── Phase 1 (Wiki Gen) ──────────────────────┐
    │       │                                    │
    │   Phase 2 (Graph Bootstrap) ───────────────┤
    │           │                                │
    │       Phase 3 (MCP Servers) ───────────────┤
    │               │                            │
    │           Phase 4 (Feedback Loop)          │
    │               │                            │
    │           Phase 5 (Scale)                  │
    │               │                            │
    └───────────────└── Phase 6 (Explorer UI) ───┘
                        (needs Phase 3 stable)
```

---

## Key Configuration Constants

```python
# config.py
GCS_BUCKET = "{project}-telcopedia"
ALLOYDB_CONN = secret("alloydb-connection-string")
AGE_GRAPH = "telcopedia"
EMBEDDING_MODEL = "text-embedding-004"
GENERATION_LLM = "claude-sonnet@vertex-ai"
EMBEDDING_DIM = 768
RRF_K = 60
HYBRID_RELIABILITY_WEIGHT = 0.3
STALE_THRESHOLD_DAYS = 7
MAX_JOIN_HOPS = 3
BQ_SAMPLE_ROWS = 10_000
```

---

## Operational Runbook Summary

### Add a new table
```bash
# 1. Generate article + graph node
curl -X POST $MCP1_URL/tools/generate_table_article \
  -d '{"table_id": "new_table", "dataset": "ran_kpis"}'

# 2. Assign to context
curl -X POST $MCP2_URL/tools/add_table_to_context \
  -d '{"context_id": "ran_performance", "table_id": "new_table"}'

# 3. Validate joins
curl -X POST $MCP1_URL/tools/validate_join_key \
  -d '{"src_table": "new_table", "src_col": "cell_id",
       "tgt_table": "gnb_config", "tgt_col": "cell_id"}'
```

### Diagnose poor SQL quality
1. Check `assemble_sql_context` output — are right tables returned?
2. If wrong tables: check context inference score threshold
3. If right tables, wrong joins: check `JOIN_KEY.reliability_score` in graph
4. If right joins, wrong columns: inspect `## Gotchas` and `## Business rules` in table article
5. Fix root cause → add corrected query to `benchmark/golden_dataset.json`

---

## Success Criteria Per Phase

| Phase | Gate |
|-------|------|
| 0 | All GCP resources healthy, AlloyDB AGE + pgvector confirmed working |
| 1 | 50 tables have valid wiki articles; `index.md` navigable with correct backlinks |
| 2 | BFS join path query returns correct hops for 5 known table pairs; staleness propagation confirmed |
| 3 | 5 golden test queries return correct tables + join paths via MCP-3 alone |
| 4 | Benchmark runner shows metric improvement after 100 feedback cycles; stale detection < 24h |
| 5 | All tables generated; P95 `assemble_sql_context` < 3s under 100 concurrent users |
| 6 | Domain experts complete 50-article curation session without engineering support |
