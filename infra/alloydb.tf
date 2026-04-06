# ── AlloyDB cluster ───────────────────────────────────────────────────────────
resource "google_alloydb_cluster" "telcopedia" {
  provider   = google-beta
  cluster_id = "telcopedia-${var.environment}"
  location   = var.region
  project    = var.project_id

  initial_user {
    user     = "telcopedia"
    password = var.alloydb_password
  }

  network_config {
    network = "projects/${var.project_id}/global/networks/default"
  }

  labels = {
    environment = var.environment
    service     = "telcopedia"
  }
}

# ── Primary instance ─────────────────────────────────────────────────────────
resource "google_alloydb_instance" "primary" {
  provider      = google-beta
  cluster       = google_alloydb_cluster.telcopedia.name
  instance_id   = "telcopedia-primary"
  instance_type = "PRIMARY"

  machine_config {
    cpu_count = 2   # 2 vCPU / 16 GB — increase for production
  }

  database_flags = {
    "shared_preload_libraries" = "age,vector"
    "max_connections"          = "200"
  }
}

# ── Store connection string in Secret Manager ─────────────────────────────────
resource "google_secret_manager_secret" "alloydb_conn" {
  secret_id = "alloydb-connection-string"
  project   = var.project_id

  replication {
    auto {}
  }
}

resource "google_secret_manager_secret_version" "alloydb_conn" {
  secret = google_secret_manager_secret.alloydb_conn.id
  secret_data = format(
    "postgresql://telcopedia:%s@%s/telcopedia",
    var.alloydb_password,
    google_alloydb_instance.primary.ip_address
  )
}

output "alloydb_ip" {
  value     = google_alloydb_instance.primary.ip_address
  sensitive = true
}
