#!/usr/bin/env python3
"""Quick launcher for the wiki viewer without Docker.

Usage:
    python run_viewer.py

Requires:
    pip install fastapi uvicorn markdown jinja2 pydantic-settings httpx google-cloud-storage

The .env file must be configured with GCS_ENDPOINT=http://localhost:4443 for local dev.
fake-gcs-server must be running: docker compose up -d gcs
"""
import os
import sys

# Make sure the project root is on PYTHONPATH
sys.path.insert(0, os.path.dirname(__file__))

if __name__ == "__main__":
    import uvicorn
    print("Starting Telcopedia Wiki Viewer at http://localhost:8080")
    print("Press Ctrl+C to stop.\n")
    uvicorn.run(
        "wiki.viewer.main:app",
        host="0.0.0.0",
        port=8080,
        reload=True,
        reload_dirs=["wiki/viewer"],
    )
