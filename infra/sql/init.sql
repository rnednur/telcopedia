-- Telcopedia database initialization
-- Runs once on first container start

-- Extensions
CREATE EXTENSION IF NOT EXISTS age;
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_trgm;

-- Load AGE
LOAD 'age';
SET search_path = ag_catalog, "$user", public;

-- Create the property graph
SELECT create_graph('telcopedia');

-- ── pgvector table for wiki article embeddings ────────────────────────────
CREATE TABLE IF NOT EXISTS wiki_embeddings (
    node_id         TEXT PRIMARY KEY,
    node_type       TEXT NOT NULL,       -- Table | Column | Context | Concept | Domain | Join
    article_path    TEXT NOT NULL,       -- GCS path: wiki/tables/cell_kpi_hourly.md
    article_text    TEXT NOT NULL,
    embedding       vector(384),         -- local: all-MiniLM-L6-v2 (384d); prod: text-embedding-004 (768d)
    context_ids     TEXT[]  DEFAULT '{}',
    domain          TEXT,
    staleness_status TEXT DEFAULT 'FRESH', -- FRESH | STALE | SCHEMA_CHANGED
    updated_at      TIMESTAMPTZ DEFAULT now()
);

CREATE INDEX IF NOT EXISTS wiki_embeddings_vec_idx
    ON wiki_embeddings USING ivfflat (embedding vector_cosine_ops)
    WITH (lists = 100);

CREATE INDEX IF NOT EXISTS wiki_embeddings_fts_idx
    ON wiki_embeddings USING gin(to_tsvector('english', article_text));

CREATE INDEX IF NOT EXISTS wiki_embeddings_context_idx
    ON wiki_embeddings USING gin(context_ids);

-- ── Schema snapshots (for drift detection) ────────────────────────────────
CREATE TABLE IF NOT EXISTS schema_snapshots (
    table_id        TEXT NOT NULL,
    dataset         TEXT NOT NULL,
    snapshot_at     TIMESTAMPTZ DEFAULT now(),
    columns         JSONB NOT NULL,     -- [{name, type, mode, description}]
    row_count       BIGINT,
    PRIMARY KEY (table_id, snapshot_at)
);

-- ── Query feedback log ────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS query_feedback (
    id              BIGSERIAL PRIMARY KEY,
    query_id        TEXT NOT NULL,
    nl_query        TEXT NOT NULL,
    context_ids     TEXT[],
    generated_sql   TEXT,
    corrected_sql   TEXT,
    success         BOOLEAN NOT NULL,
    failure_mode    TEXT,   -- wrong_table | wrong_join | wrong_column | null
    tables_used     TEXT[],
    joins_used      JSONB,  -- [{src_table, src_col, tgt_table, tgt_col}]
    created_at      TIMESTAMPTZ DEFAULT now()
);

-- ── Article versions ──────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS article_versions (
    id              BIGSERIAL PRIMARY KEY,
    node_id         TEXT NOT NULL,
    version         INT NOT NULL,
    article_path    TEXT NOT NULL,      -- GCS path to this version
    changed_at      TIMESTAMPTZ DEFAULT now(),
    change_reason   TEXT,               -- schema_change | feedback | manual
    UNIQUE (node_id, version)
);
