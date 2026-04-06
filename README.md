# Telcopedia

A wiki platform for telecom data teams — combining a browsable article editor, TMForum Open API entity documentation, and hybrid semantic search.

## What it is

Telcopedia is a self-hosted wiki for data and analytics teams working on telecom data platforms. It stores wiki articles as markdown files in Google Cloud Storage (or a local emulator) and provides:

- **Wiki Viewer / Editor** — browse, read, and edit articles with a live markdown editor
- **TMForum article generator** — pulls entity schemas from the [TMForum Open API GitHub repo](https://github.com/tmforum-apis/Open_Api_And_Data_Model) and generates one article per entity across all domains (~1,100 articles)
- **Hybrid search** — BM25 + pgvector (Reciprocal Rank Fusion) semantic search over all articles, with a fallback to filename-based search when the search stack isn't running
- **Article authoring** — four modes: template, context builder (table picker + join builder), AI transform (paste JSON → LLM generates markdown), and direct upload
- **MCP servers** — three FastAPI microservices for metadata generation, context management, and search

## Architecture

```
Browser
  └─ wiki-viewer (FastAPI, port 8080)
       ├─ Reads/writes .md articles → fake-gcs-server (local) / GCS (prod)
       ├─ POST /api/ai-transform → mcp-metadata (port 8001)
       └─ GET  /api/search       → mcp-search (port 8003)  ← falls back to filename search

mcp-metadata  (port 8001)  — BigQuery table article generation, LLM (OpenRouter / Vertex AI)
mcp-context   (port 8002)  — context inference from natural language queries
mcp-search    (port 8003)  — hybrid BM25 + pgvector search (RRF fusion)

PostgreSQL + pgvector + Apache AGE  — embeddings table, graph edges, schema snapshots
fake-gcs-server                     — local GCS emulator (fsouza/fake-gcs-server)
```

## Quick start

```bash
# 1. Clone
git clone https://github.com/rnednur/telcopedia.git
cd telcopedia

# 2. Configure
cp .env.example .env
# Edit .env — set OPENROUTER_API_KEY (or Vertex AI credentials) if you want AI features

# 3. Start (wiki viewer + local GCS only — no postgres needed)
docker compose up -d gcs wiki-viewer

# 4. Generate TMForum articles
pip install google-cloud-storage
python -m wiki.generator.run_tmf --dry-run --domain Customer   # preview
python -m wiki.generator.run_tmf                               # all domains

# 5. Open
open http://localhost:8080
```

### Full stack (with semantic search)

```bash
# Start everything including PostgreSQL and all MCP servers
docker compose up -d

# Index all GCS articles into the vector store
python -m wiki.generator.index_articles

# Search is now semantic (BM25 + pgvector RRF)
```

## Project layout

```
wiki/
  viewer/          # FastAPI wiki viewer + editor (port 8080)
  generator/       # Article generators + GCS writer + embedder
    run_tmf.py       # CLI: generate TMForum entity articles
    run.py           # CLI: generate BigQuery table articles
    index_articles.py # CLI: bulk-index GCS articles into wiki_embeddings

mcp/
  metadata/        # MCP-1: article generation + LLM transform (port 8001)
  context/         # MCP-2: context inference (port 8002)
  search/          # MCP-3: hybrid BM25 + pgvector search (port 8003)

graph/             # Apache AGE graph utilities (join paths)
infra/
  sql/init.sql     # PostgreSQL schema (pgvector, AGE, wiki_embeddings)

config.py          # Pydantic settings (all env vars)
docker-compose.yml # Full local stack
```

## Key concepts

| Term | Meaning |
|------|---------|
| **Table** | A BigQuery (or other) table documented in the wiki |
| **Context** | A named analytical workspace — a curated set of tables + joins for a specific analytical purpose (e.g. FWA = Fixed Wireless Access analytics) |
| **Concept** | A business/domain term defined in the wiki |
| **TMForum entity** | An entity from the TMForum Open API standard (e.g. `Customer`, `ServiceOrder`) |

## Configuration

Key `.env` variables:

```bash
GCS_BUCKET=telcopedia-local
GCS_ENDPOINT=http://localhost:4443      # omit for real GCS

DATABASE_URL=postgresql+asyncpg://telcopedia:telcopedia@localhost:5432/telcopedia
DATABASE_URL_SYNC=postgresql://telcopedia:telcopedia@localhost:5432/telcopedia

LLM_PROVIDER=openrouter                 # or vertex
OPENROUTER_API_KEY=sk-or-...

USE_LOCAL_EMBEDDINGS=true               # false = Vertex AI text-embedding-004
BQ_PROJECT_ID=bigquery-public-data
BQ_DATASET=thelook_ecommerce
```

## License

MIT — see [LICENSE](LICENSE).
