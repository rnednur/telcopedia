"""Telcopedia Wiki Viewer — FastAPI app for reading and editing wiki articles.

Reads/writes markdown articles from GCS (or fake-gcs-server in local dev).
Runs on port 8004.

Routes:
  GET  /                   → redirect to browse
  GET  /browse             → article tree + welcome panel
  GET  /article/{path:path}  → view rendered article
  POST /article/{path:path}  → save updated markdown
  POST /regenerate/{table_id} → call MCP-1 to regenerate a table article
  GET  /api/tree           → JSON article tree for sidebar
  GET  /api/raw/{path:path}   → raw markdown text (for editor)
  GET  /api/template/{type}   → markdown template for table/context/concept
  POST /api/ai-transform      → JSON metadata → markdown via LLM (MCP-1)
  POST /api/upload            → upload .md file to GCS (versions on conflict)
"""
from __future__ import annotations

import logging
import re
from datetime import datetime
from pathlib import PurePosixPath
from typing import Optional

import httpx
import markdown
from fastapi import FastAPI, Form, HTTPException, Request, UploadFile
from pydantic import BaseModel
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from markdown.extensions.tables import TableExtension
from markdown.extensions.fenced_code import FencedCodeExtension
from markdown.extensions.toc import TocExtension

from config import settings

log = logging.getLogger(__name__)

app = FastAPI(title="Telcopedia Wiki Viewer", docs_url=None, redoc_url=None)
templates = Jinja2Templates(directory="wiki/viewer/templates")

_MD_EXTENSIONS = [
    TableExtension(),
    FencedCodeExtension(),
    TocExtension(permalink=True),
    "nl2br",
]

# ── GCS helper ────────────────────────────────────────────────────────────────

def _gcs():
    from wiki.generator.gcs_writer import GCSWriter
    return GCSWriter()


# ── Wikilink → URL conversion ─────────────────────────────────────────────────

_WIKILINK_RE = re.compile(r"\[\[([^\]|#]+?)(?:#[^\]]+?)?(?:\|([^\]]+?))?\]\]")


def _resolve_wikilinks(md_text: str) -> str:
    """Convert [[table_name]] and [[contexts/foo]] to clickable HTML links."""
    def _replace(m: re.Match) -> str:
        target = m.group(1).strip()
        label = m.group(2) or target
        # Normalise path: add folder prefix if bare name
        if "/" not in target:
            # Bare name — link to the article search
            url = f"/article/{target}"
        else:
            url = f"/article/{target}"
        return f'<a href="{url}" class="wikilink">{label}</a>'
    return _WIKILINK_RE.sub(_replace, md_text)


def _render(md_text: str) -> str:
    text_with_links = _resolve_wikilinks(md_text)
    return markdown.markdown(text_with_links, extensions=_MD_EXTENSIONS)


# ── Article tree helpers ──────────────────────────────────────────────────────

_SECTION_ORDER = [
    # Legacy BQ sections
    "tables", "contexts", "concepts", "joins", "domains", "_meta",
    # TMForum domains
    "Common", "EngagedParty", "Customer", "Customer360",
    "Product", "Service", "Resource",
    "Analytics", "MarketingSales", "Iot",
]
_SECTION_LABELS = {
    "tables": "Tables",
    "contexts": "Contexts",
    "concepts": "Concepts",
    "joins": "Joins",
    "domains": "Domains",
    "_meta": "Meta",
    # TMForum domains
    "Common": "TMF Common",
    "EngagedParty": "TMF Engaged Party",
    "Customer": "TMF Customer",
    "Customer360": "TMF Customer 360",
    "Product": "TMF Product",
    "Service": "TMF Service",
    "Resource": "TMF Resource",
    "Analytics": "TMF Analytics",
    "MarketingSales": "TMF Marketing & Sales",
    "Iot": "TMF IoT",
}
_SECTION_ICONS = {
    "tables": "🗄",
    "contexts": "📦",
    "concepts": "💡",
    "joins": "🔗",
    "domains": "🌐",
    "_meta": "📊",
    # TMForum domains
    "Common": "🔷",
    "EngagedParty": "🤝",
    "Customer": "👤",
    "Customer360": "🔍",
    "Product": "📦",
    "Service": "⚙️",
    "Resource": "🔧",
    "Analytics": "📈",
    "MarketingSales": "🛒",
    "Iot": "📡",
}


def _build_tree(paths: list[str]) -> list[dict]:
    """Group GCS paths into a tree structure for the sidebar."""
    sections: dict[str, list[dict]] = {}
    root_files = []

    for path in sorted(paths):
        parts = path.split("/")
        if len(parts) == 1:
            root_files.append({"path": path, "name": path})
            continue
        folder = parts[0]
        name = "/".join(parts[1:])
        if not name:
            continue
        sections.setdefault(folder, []).append({"path": path, "name": name})

    tree = []
    # Root files first (index.md)
    for f in root_files:
        if f["name"] != "index.md":
            tree.append({"type": "file", **f})

    for section in _SECTION_ORDER:
        if section not in sections:
            continue
        items = sections.pop(section)
        # Sort: index.md first, then alphabetical
        items.sort(key=lambda x: ("" if x["name"] == "index.md" else x["name"]))
        tree.append({
            "type": "section",
            "id": section,
            "label": _SECTION_LABELS.get(section, section),
            "icon": _SECTION_ICONS.get(section, "📄"),
            "items": items,
        })

    # Any remaining unknown sections
    for section, items in sorted(sections.items()):
        items.sort(key=lambda x: x["name"])
        tree.append({
            "type": "section",
            "id": section,
            "label": section.title(),
            "icon": "📄",
            "items": items,
        })

    return tree


# ── Routes ────────────────────────────────────────────────────────────────────

@app.get("/", response_class=RedirectResponse)
async def root():
    return "/browse"


@app.get("/browse", response_class=HTMLResponse)
async def browse(request: Request):
    gcs = _gcs()
    try:
        all_paths = gcs.list_prefix("")
        md_paths = [p for p in all_paths if p.endswith(".md")]
    except Exception as exc:
        log.warning("GCS unavailable: %s", exc)
        md_paths = []
    tree = _build_tree(md_paths)
    return templates.TemplateResponse(request, "wiki.html", {
        "tree": tree,
        "active_path": None,
        "content_html": "<p class='empty-state'>Select an article from the sidebar.</p>",
        "raw_md": "",
        "article_title": "Telcopedia",
        "last_updated": None,
        "total_articles": len(md_paths),
    })


@app.get("/article/{path:path}", response_class=HTMLResponse)
async def view_article(request: Request, path: str):
    gcs = _gcs()
    all_paths = gcs.list_prefix("")
    md_paths = [p for p in all_paths if p.endswith(".md")]
    tree = _build_tree(md_paths)

    # Try the path as-is, then with .md suffix
    for candidate in [path, path + ".md", path.replace(".md", "") + ".md"]:
        if gcs.exists(candidate):
            raw = gcs.read(candidate)
            content_html = _render(raw)
            title = path.split("/")[-1].replace(".md", "")
            return templates.TemplateResponse(request, "wiki.html", {
                "tree": tree,
                "active_path": candidate,
                "content_html": content_html,
                "raw_md": raw,
                "article_title": title,
                "last_updated": datetime.utcnow().strftime("%Y-%m-%d"),
                "total_articles": len(md_paths),
            })

    # Fallback: bare name wikilink (e.g. [[products]]) — search all paths by basename
    bare = path.split("/")[-1].lower().removesuffix(".md")
    matches = [p for p in md_paths if p.split("/")[-1].lower().removesuffix(".md") == bare]
    if len(matches) == 1:
        return RedirectResponse(f"/article/{matches[0]}", status_code=302)
    if len(matches) > 1:
        # Multiple matches — show disambiguation list
        links = "".join(f"<li><a href='/article/{m}'>{m}</a></li>" for m in sorted(matches))
        content_html = f"<h2>Disambiguation: <code>{bare}</code></h2><ul>{links}</ul>"
        return templates.TemplateResponse(request, "wiki.html", {
            "tree": tree,
            "active_path": None,
            "content_html": content_html,
            "raw_md": "",
            "article_title": bare,
            "last_updated": None,
            "total_articles": len(md_paths),
        })

    raise HTTPException(status_code=404, detail=f"Article not found: {path}")


class SaveRequest(BaseModel):
    markdown_text: str


@app.post("/article/{path:path}", response_class=JSONResponse)
async def save_article(path: str, body: SaveRequest):
    """Save updated markdown back to GCS."""
    if not path.endswith(".md"):
        path = path + ".md"
    gcs = _gcs()
    gcs.write(path, body.markdown_text)
    return {"status": "saved", "path": path}


@app.get("/api/raw/{path:path}")
async def get_raw(path: str):
    """Return raw markdown for the editor."""
    gcs = _gcs()
    for candidate in [path, path + ".md"]:
        if gcs.exists(candidate):
            return JSONResponse({"path": candidate, "markdown": gcs.read(candidate)})
    raise HTTPException(status_code=404, detail=f"Not found: {path}")


@app.get("/api/render", response_class=JSONResponse)
async def render_preview(md: str):
    """Render markdown to HTML — used by the live editor preview."""
    return {"html": _render(md)}


@app.post("/api/regenerate/{table_id}")
async def regenerate_article(table_id: str, domain: str = "unknown"):
    """Call MCP-1 to regenerate a table article."""
    async with httpx.AsyncClient(timeout=120) as client:
        try:
            resp = await client.post(
                f"{settings.mcp_metadata_url}/tools/generate_table_article",
                json={"table_id": table_id, "domain": domain, "force_refresh": True},
            )
            resp.raise_for_status()
            return resp.json()
        except httpx.ConnectError:
            raise HTTPException(status_code=503, detail="MCP metadata server unavailable")


@app.get("/api/tree")
async def api_tree():
    """Return the article tree as JSON for dynamic sidebar updates."""
    gcs = _gcs()
    all_paths = gcs.list_prefix("")
    md_paths = [p for p in all_paths if p.endswith(".md")]
    return {"tree": _build_tree(md_paths), "total": len(md_paths)}


# ── Article authoring helpers ──────────────────────────────────────────────────

_ARTICLE_TEMPLATES: dict[str, str] = {
    "table": """\
# table_name
**Schema**: `dataset.table_name`
**Domain**:
**Owner**:

## Description

## Columns
| Column | Type | Description |
|--------|------|-------------|
| id | STRING | Primary key |

## Usage Notes

## Related Tables
""",
    "context": """\
# context_name
**Purpose**:
**Owner**:
**Status**: active

## Tables Used
- [[table_one]]
- [[table_two]]

## Key Joins
| Left | Right | On | Type |
|------|-------|----|------|
| table_one | table_two | id | INNER |

## Common Use Cases

## Sample Query
```sql
SELECT *
FROM table_one t1
JOIN table_two t2 ON t1.id = t2.id
```
""",
    "concept": """\
# ConceptName
**Domain**:
**Also known as**:

## Definition

## Why it matters

## Related Tables

## Related Concepts
""",
    "join": """\
# table_a__table_b
**Tables**: [[table_a]], [[table_b]]
**Join column**:
**Type**: INNER

## When to use

## Gotchas
""",
}


@app.get("/api/template/{article_type}")
async def get_template(article_type: str):
    """Return the markdown template for a given article type."""
    tmpl = _ARTICLE_TEMPLATES.get(article_type.lower())
    if not tmpl:
        raise HTTPException(status_code=404, detail=f"No template for type: {article_type}")
    return {"template": tmpl, "type": article_type}


class AITransformRequest(BaseModel):
    json_input: str
    article_type: str = "table"
    article_name: str


@app.post("/api/ai-transform")
async def ai_transform(body: AITransformRequest):
    """Send metadata JSON to MCP-1 for LLM-powered markdown generation."""
    gcs = _gcs()
    try:
        all_paths = gcs.list_prefix("")
        existing_tables = [
            p.split("/")[-1].removesuffix(".md")
            for p in all_paths
            if p.endswith(".md") and not p.endswith("index.md")
        ]
    except Exception:
        existing_tables = []

    async with httpx.AsyncClient(timeout=90) as client:
        try:
            resp = await client.post(
                f"{settings.mcp_metadata_url}/tools/transform_json_to_article",
                json={
                    "json_input": body.json_input,
                    "article_type": body.article_type,
                    "article_name": body.article_name,
                    "existing_tables": existing_tables,
                },
            )
            resp.raise_for_status()
            return resp.json()
        except httpx.ConnectError:
            raise HTTPException(status_code=503, detail="MCP metadata server unavailable")


@app.post("/api/upload")
async def upload_article(
    file: UploadFile,
    section: str = Form(default="tables"),
):
    """Upload a .md file to GCS. If the path already exists, archives the old version."""
    filename = file.filename or "untitled.md"
    if not filename.endswith(".md"):
        filename += ".md"

    content = (await file.read()).decode("utf-8")
    gcs = _gcs()
    path = f"{section}/{filename}"

    if gcs.exists(path):
        ts = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
        archive_path = path.removesuffix(".md") + f"_{ts}.md"
        gcs.write(archive_path, gcs.read(path))

    gcs.write(path, content)
    return {"status": "uploaded", "path": path}


# ── Search ─────────────────────────────────────────────────────────────────────

@app.get("/api/search")
async def search_articles(q: str, top_k: int = 15):
    """Hybrid search: tries MCP-3 semantic search first, falls back to GCS name search."""
    if not q.strip():
        return {"results": [], "query": q, "source": "none", "total": 0}

    # ── Try MCP-3 semantic search ──────────────────────────────────────────
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            resp = await client.post(
                f"{settings.mcp_search_url}/tools/search_assets",
                json={"query": q, "top_k": top_k},
            )
            if resp.status_code == 200:
                data = resp.json()
                return {**data, "source": "semantic"}
    except (httpx.ConnectError, httpx.TimeoutException):
        pass  # MCP not running — fall through to local search

    # ── Fallback: GCS filename + path substring search ─────────────────────
    gcs = _gcs()
    try:
        all_paths = gcs.list_prefix("")
        q_lower = q.lower()
        results = []
        for p in sorted(all_paths):
            if not p.endswith(".md"):
                continue
            name = p.split("/")[-1].removesuffix(".md")
            section = p.split("/")[0] if "/" in p else ""
            if q_lower in name.lower() or q_lower in section.lower():
                results.append({
                    "node_id": name,
                    "node_type": section,
                    "article_path": p,
                    "rrf_score": None,
                })
        results = results[:top_k]
        return {"query": q, "results": results, "total": len(results), "source": "filename"}
    except Exception as exc:
        log.warning("Search fallback failed: %s", exc)
        return {"query": q, "results": [], "total": 0, "source": "error"}
