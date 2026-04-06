variable "project_id" {
  type        = string
  description = "GCP project ID"
}

variable "region" {
  type        = string
  default     = "us-central1"
  description = "GCP region for all resources"
}

variable "alloydb_password" {
  type        = string
  sensitive   = true
  description = "AlloyDB primary user password"
}

variable "environment" {
  type    = string
  default = "prod"
}
