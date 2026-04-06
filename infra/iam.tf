# ── Service Accounts ──────────────────────────────────────────────────────────

resource "google_service_account" "mcp" {
  account_id   = "telcopedia-mcp"
  display_name = "Telcopedia MCP Servers"
  project      = var.project_id
}

resource "google_service_account" "cron" {
  account_id   = "telcopedia-cron"
  display_name = "Telcopedia Staleness Cron"
  project      = var.project_id
}

resource "google_service_account" "explorer" {
  account_id   = "telcopedia-explorer"
  display_name = "Telcopedia Explorer UI"
  project      = var.project_id
}

# ── IAM bindings: MCP service account ────────────────────────────────────────

# BigQuery read access
resource "google_project_iam_member" "mcp_bq_reader" {
  project = var.project_id
  role    = "roles/bigquery.dataViewer"
  member  = "serviceAccount:${google_service_account.mcp.email}"
}

resource "google_project_iam_member" "mcp_bq_job_user" {
  project = var.project_id
  role    = "roles/bigquery.jobUser"
  member  = "serviceAccount:${google_service_account.mcp.email}"
}

# GCS read/write on wiki bucket
resource "google_storage_bucket_iam_member" "mcp_gcs_admin" {
  bucket = google_storage_bucket.wiki.name
  role   = "roles/storage.objectAdmin"
  member = "serviceAccount:${google_service_account.mcp.email}"
}

# Secret Manager read (database URL, API keys)
resource "google_secret_manager_secret_iam_member" "mcp_alloydb_conn" {
  secret_id = google_secret_manager_secret.alloydb_conn.secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.mcp.email}"
}

# AlloyDB client
resource "google_project_iam_member" "mcp_alloydb_client" {
  project = var.project_id
  role    = "roles/alloydb.client"
  member  = "serviceAccount:${google_service_account.mcp.email}"
}

# Vertex AI (for embeddings + LLM)
resource "google_project_iam_member" "mcp_vertex_user" {
  project = var.project_id
  role    = "roles/aiplatform.user"
  member  = "serviceAccount:${google_service_account.mcp.email}"
}

# ── IAM bindings: Cron service account ────────────────────────────────────────

resource "google_project_iam_member" "cron_bq_reader" {
  project = var.project_id
  role    = "roles/bigquery.dataViewer"
  member  = "serviceAccount:${google_service_account.cron.email}"
}

resource "google_storage_bucket_iam_member" "cron_gcs_writer" {
  bucket = google_storage_bucket.wiki.name
  role   = "roles/storage.objectAdmin"
  member = "serviceAccount:${google_service_account.cron.email}"
}

resource "google_project_iam_member" "cron_alloydb_client" {
  project = var.project_id
  role    = "roles/alloydb.client"
  member  = "serviceAccount:${google_service_account.cron.email}"
}

# ── IAM bindings: Explorer service account ────────────────────────────────────

resource "google_storage_bucket_iam_member" "explorer_gcs_reader" {
  bucket = google_storage_bucket.wiki.name
  role   = "roles/storage.objectViewer"
  member = "serviceAccount:${google_service_account.explorer.email}"
}

resource "google_project_iam_member" "explorer_alloydb_client" {
  project = var.project_id
  role    = "roles/alloydb.client"
  member  = "serviceAccount:${google_service_account.explorer.email}"
}
