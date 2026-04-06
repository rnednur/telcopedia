"""Central configuration — loaded from environment / .env file."""
from __future__ import annotations

from typing import Optional
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # GCP
    gcp_project_id: str = "your-gcp-project-id"
    gcp_region: str = "us-central1"

    # GCS
    gcs_bucket: str = "your-project-telcopedia"
    gcs_endpoint: Optional[str] = None       # None = real GCS; set for fake-gcs-server

    # Database
    database_url: str = "postgresql+asyncpg://telcopedia:telcopedia@localhost:5432/telcopedia"
    database_url_sync: str = "postgresql://telcopedia:telcopedia@localhost:5432/telcopedia"

    # BigQuery
    bq_project_id: str = "bigquery-public-data"
    bq_dataset: str = "thelook_ecommerce"
    bq_sample_rows: int = 10_000

    # LLM
    llm_provider: str = "openrouter"         # vertex | openrouter
    openrouter_api_key: str = ""
    vertex_project_id: str = ""
    vertex_location: str = "us-central1"

    # Embeddings
    embedding_model: str = "text-embedding-004"
    embedding_dim: int = 768
    local_embedding_model: str = "all-MiniLM-L6-v2"
    use_local_embeddings: bool = True        # True for dev; False in production

    # MCP URLs
    mcp_metadata_url: str = "http://localhost:8001"
    mcp_context_url: str = "http://localhost:8002"
    mcp_search_url: str = "http://localhost:8003"

    # Graph / search tuning
    age_graph: str = "telcopedia"
    stale_threshold_days: int = 7
    max_join_hops: int = 3
    rrf_k: int = 60
    hybrid_reliability_weight: float = 0.3

    @property
    def effective_embedding_dim(self) -> int:
        """Returns actual dim based on which embedding model is active."""
        if self.use_local_embeddings:
            return 384   # all-MiniLM-L6-v2
        return self.embedding_dim


settings = Settings()
