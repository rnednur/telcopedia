"""GCS writer — handles both real GCS and fake-gcs-server for local dev."""
from __future__ import annotations

import logging

from config import settings

log = logging.getLogger(__name__)


class GCSWriter:
    def __init__(self, bucket_name: str | None = None, endpoint: str | None = None):
        from google.cloud import storage  # lazy import

        self._bucket_name = bucket_name or settings.gcs_bucket
        endpoint = endpoint or settings.gcs_endpoint

        if endpoint:
            # fake-gcs-server: anonymous credentials + custom endpoint
            from google.auth.credentials import AnonymousCredentials
            self._client = storage.Client(
                project=settings.gcp_project_id or "local",
                credentials=AnonymousCredentials(),
                client_options={"api_endpoint": endpoint},
            )
        else:
            self._client = storage.Client(project=settings.gcp_project_id)

        self._bucket = self._client.bucket(self._bucket_name)

    def write(self, path: str, content: str, content_type: str = "text/markdown") -> str:
        """Write content to GCS. Returns the gs:// URI."""
        blob = self._bucket.blob(path)
        blob.upload_from_string(content.encode("utf-8"), content_type=content_type)
        uri = f"gs://{self._bucket_name}/{path}"
        log.debug("Wrote %d bytes to %s", len(content), uri)
        return uri

    def read(self, path: str) -> str:
        """Read and return the content of a GCS object."""
        blob = self._bucket.blob(path)
        return blob.download_as_text(encoding="utf-8")

    def exists(self, path: str) -> bool:
        return self._bucket.blob(path).exists()

    def list_prefix(self, prefix: str) -> list[str]:
        """List all blob paths under a given prefix."""
        return [b.name for b in self._client.list_blobs(self._bucket_name, prefix=prefix)]

    def ensure_bucket(self) -> None:
        """Create the bucket if it doesn't exist (useful for local dev init)."""
        if not self._bucket.exists():
            self._bucket.create(location=settings.gcp_region)
            log.info("Created bucket gs://%s", self._bucket_name)
