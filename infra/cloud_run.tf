locals {
  registry = "${var.region}-docker.pkg.dev/${var.project_id}/telcopedia"

  mcp_common_env = [
    {
      name  = "GCS_BUCKET"
      value = google_storage_bucket.wiki.name
    },
    {
      name  = "GCP_PROJECT_ID"
      value = var.project_id
    },
    {
      name  = "GCP_REGION"
      value = var.region
    },
    {
      name  = "AGE_GRAPH"
      value = "telcopedia"
    },
  ]
}

# ── Artifact Registry repository ──────────────────────────────────────────────
resource "google_artifact_registry_repository" "telcopedia" {
  location      = var.region
  repository_id = "telcopedia"
  format        = "DOCKER"
  project       = var.project_id
}

# ── MCP-1: Metadata Generation ────────────────────────────────────────────────
resource "google_cloud_run_v2_service" "mcp_metadata" {
  name     = "telcopedia-mcp-metadata"
  location = var.region
  project  = var.project_id

  template {
    service_account = google_service_account.mcp.email
    scaling { min_instance_count = 1 }

    containers {
      image = "${local.registry}/mcp-metadata:latest"

      resources {
        limits = { memory = "2Gi", cpu = "1" }
      }

      dynamic "env" {
        for_each = local.mcp_common_env
        content {
          name  = env.value.name
          value = env.value.value
        }
      }

      env {
        name = "DATABASE_URL"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.alloydb_conn.secret_id
            version = "latest"
          }
        }
      }
    }
  }
}

# ── MCP-2: Context Management ─────────────────────────────────────────────────
resource "google_cloud_run_v2_service" "mcp_context" {
  name     = "telcopedia-mcp-context"
  location = var.region
  project  = var.project_id

  template {
    service_account = google_service_account.mcp.email
    scaling { min_instance_count = 1 }

    containers {
      image = "${local.registry}/mcp-context:latest"

      resources {
        limits = { memory = "2Gi", cpu = "1" }
      }

      dynamic "env" {
        for_each = local.mcp_common_env
        content {
          name  = env.value.name
          value = env.value.value
        }
      }

      env {
        name = "DATABASE_URL"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.alloydb_conn.secret_id
            version = "latest"
          }
        }
      }
    }
  }
}

# ── MCP-3: Asset Search ───────────────────────────────────────────────────────
resource "google_cloud_run_v2_service" "mcp_search" {
  name     = "telcopedia-mcp-search"
  location = var.region
  project  = var.project_id

  template {
    service_account = google_service_account.mcp.email
    scaling { min_instance_count = 1 }

    containers {
      image = "${local.registry}/mcp-search:latest"

      resources {
        limits = { memory = "2Gi", cpu = "1" }
      }

      dynamic "env" {
        for_each = local.mcp_common_env
        content {
          name  = env.value.name
          value = env.value.value
        }
      }

      env {
        name = "DATABASE_URL"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.alloydb_conn.secret_id
            version = "latest"
          }
        }
      }
    }
  }
}

# ── MCP service URLs as outputs ───────────────────────────────────────────────
output "mcp_metadata_url" {
  value = google_cloud_run_v2_service.mcp_metadata.uri
}

output "mcp_context_url" {
  value = google_cloud_run_v2_service.mcp_context.uri
}

output "mcp_search_url" {
  value = google_cloud_run_v2_service.mcp_search.uri
}
