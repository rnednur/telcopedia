"""Embedder — wraps sentence-transformers (dev) and Vertex text-embedding-004 (prod).

Upserts embeddings into the wiki_embeddings table in AlloyDB/Postgres.
"""
from __future__ import annotations

import logging
from typing import Any

import psycopg2
from pgvector.psycopg2 import register_vector

from config import settings

log = logging.getLogger(__name__)


class Embedder:
    def __init__(self, db_url: str | None = None):
        self._db_url = db_url or settings.database_url_sync
        self._model = None
        self._conn = None

    def _get_model(self):
        if self._model is None:
            if settings.use_local_embeddings:
                from sentence_transformers import SentenceTransformer
                self._model = SentenceTransformer(settings.local_embedding_model)
            else:
                # Vertex AI embeddings via google-cloud-aiplatform
                from vertexai.language_models import TextEmbeddingModel
                self._model = TextEmbeddingModel.from_pretrained(settings.embedding_model)
        return self._model

    def _get_conn(self):
        if self._conn is None or self._conn.closed:
            self._conn = psycopg2.connect(self._db_url)
            register_vector(self._conn)
        return self._conn

    def embed(self, text: str) -> list[float]:
        model = self._get_model()
        if settings.use_local_embeddings:
            vec = model.encode(text, normalize_embeddings=True)
            return vec.tolist()
        else:
            embeddings = model.get_embeddings([text])
            return embeddings[0].values

    def upsert(
        self,
        node_id: str,
        node_type: str,
        article_path: str,
        article_text: str,
        context_ids: list[str],
        domain: str | None = None,
        staleness_status: str = "FRESH",
    ) -> None:
        vec = self.embed(article_text)
        conn = self._get_conn()
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO wiki_embeddings
                    (node_id, node_type, article_path, article_text, embedding,
                     context_ids, domain, staleness_status, updated_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, now())
                ON CONFLICT (node_id) DO UPDATE SET
                    article_path     = EXCLUDED.article_path,
                    article_text     = EXCLUDED.article_text,
                    embedding        = EXCLUDED.embedding,
                    context_ids      = EXCLUDED.context_ids,
                    domain           = EXCLUDED.domain,
                    staleness_status = EXCLUDED.staleness_status,
                    updated_at       = now()
                """,
                (node_id, node_type, article_path, article_text, vec,
                 context_ids, domain, staleness_status),
            )
        conn.commit()
        log.debug("Upserted embedding for %s (%s)", node_id, node_type)
