# ── Wiki bucket ──────────────────────────────────────────────────────────────
resource "google_storage_bucket" "wiki" {
  name          = "${var.project_id}-telcopedia"
  location      = var.region
  force_destroy = false

  versioning {
    enabled = true
  }

  lifecycle_rule {
    # Keep all non-current versions for 90 days (article history)
    action { type = "Delete" }
    condition {
      num_newer_versions = 10
      days_since_noncurrent_time = 90
    }
  }

  uniform_bucket_level_access = true

  labels = {
    environment = var.environment
    service     = "telcopedia"
  }
}

# Seed the required folder structure by uploading placeholder files
resource "google_storage_bucket_object" "seed_index" {
  for_each = toset([
    "index.md",
    "tables/index.md",
    "contexts/index.md",
    "domains/index.md",
    "concepts/index.md",
    "joins/index.md",
    "_meta/staleness_report.md",
    "_meta/reliability_scores.md",
    "_meta/schema_changelog.md",
  ])

  bucket  = google_storage_bucket.wiki.name
  name    = each.value
  content = "# ${each.value}\n\n*Auto-generated. Will be replaced on first article generation.*\n"

  lifecycle {
    ignore_changes = [content]   # never overwrite after first creation
  }
}
