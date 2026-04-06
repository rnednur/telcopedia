"""Bulk-index all GCS wiki articles into the wiki_embeddings table.

Reads every .md file from GCS, embeds it, and upserts into PostgreSQL
so the MCP-3 hybrid search (BM25 + pgvector) has data to work with.

Usage:
    python -m wiki.generator.index_articles               # index everything
    python -m wiki.generator.index_articles --section tables
    python -m wiki.generator.index_articles --force       # re-index existing
    python -m wiki.generator.index_articles --dry-run     # show what would be indexed
"""
from __future__ import annotations

import logging
import sys

import click
from rich.console import Console
from rich.progress import BarColumn, Progress, SpinnerColumn, TaskProgressColumn, TextColumn

console = Console()
logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")

# Map GCS folder → node_type stored in wiki_embeddings
_SECTION_TO_NODE_TYPE: dict[str, str] = {
    "tables":       "Table",
    "contexts":     "Context",
    "concepts":     "Concept",
    "joins":        "Join",
    "domains":      "Domain",
    "_meta":        "Meta",
    # TMForum domains
    "Common":       "TMFEntity",
    "EngagedParty": "TMFEntity",
    "Customer":     "TMFEntity",
    "Customer360":  "TMFEntity",
    "Product":      "TMFEntity",
    "Service":      "TMFEntity",
    "Resource":     "TMFEntity",
    "Analytics":    "TMFEntity",
    "MarketingSales": "TMFEntity",
    "Iot":          "TMFEntity",
}


def _node_type(path: str) -> str:
    section = path.split("/")[0] if "/" in path else "unknown"
    return _SECTION_TO_NODE_TYPE.get(section, "Article")


def _domain(path: str) -> str | None:
    return path.split("/")[0] if "/" in path else None


def _node_id(path: str) -> str:
    """Stable unique ID: full path without .md extension."""
    return path.removesuffix(".md")


@click.command()
@click.option("--section", default=None, help="Only index a specific section (e.g. tables, Customer)")
@click.option("--force", is_flag=True, help="Re-index articles that already exist in wiki_embeddings")
@click.option("--dry-run", is_flag=True, help="Show what would be indexed without writing anything")
@click.option("--batch-size", default=50, show_default=True, help="Commit every N articles")
def main(section: str | None, force: bool, dry_run: bool, batch_size: int) -> None:
    from wiki.generator.embedder import Embedder
    from wiki.generator.gcs_writer import GCSWriter

    gcs = GCSWriter()
    embedder = None if dry_run else Embedder()

    console.print("[bold]Telcopedia Article Indexer[/bold]")
    console.print(f"  Section  : [cyan]{section or 'all'}[/cyan]")
    if force:   console.print("  [yellow]FORCE — re-indexing existing articles[/yellow]")
    if dry_run: console.print("  [yellow]DRY RUN — nothing will be written[/yellow]")

    # Gather paths
    all_paths = [p for p in gcs.list_prefix("") if p.endswith(".md")]
    if section:
        all_paths = [p for p in all_paths if p.split("/")[0] == section]
    # Skip index.md files — they're navigation aids, not article content
    all_paths = [p for p in all_paths if p.split("/")[-1] != "index.md"]

    console.print(f"\n  Found [cyan]{len(all_paths)}[/cyan] articles to consider\n")

    # Check which node_ids already exist (skip unless --force)
    existing: set[str] = set()
    if not force and not dry_run:
        try:
            import psycopg2
            from config import settings
            conn = psycopg2.connect(settings.database_url_sync)
            with conn.cursor() as cur:
                cur.execute("SELECT node_id FROM wiki_embeddings")
                existing = {row[0] for row in cur.fetchall()}
            conn.close()
            console.print(f"  [dim]{len(existing)} already indexed — skipping (use --force to re-index)[/dim]\n")
        except Exception as exc:
            console.print(f"  [yellow]Could not check existing index: {exc}[/yellow]")

    indexed = skipped = errors = 0

    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TaskProgressColumn(),
        console=console,
    ) as progress:
        task = progress.add_task("Indexing…", total=len(all_paths))

        for path in all_paths:
            node_id = _node_id(path)
            progress.update(task, description=f"[cyan]{path}[/cyan]")

            if node_id in existing:
                skipped += 1
                progress.advance(task)
                continue

            try:
                text = gcs.read(path)
            except Exception as exc:
                console.print(f"  [red]Read error {path}: {exc}[/red]")
                errors += 1
                progress.advance(task)
                continue

            if dry_run:
                console.print(f"  [dim]would index[/dim] {path} ({len(text)} chars, type={_node_type(path)})")
                indexed += 1
                progress.advance(task)
                continue

            try:
                embedder.upsert(
                    node_id=node_id,
                    node_type=_node_type(path),
                    article_path=path,
                    article_text=text[:8000],   # cap at 8k chars for embedding
                    context_ids=[],
                    domain=_domain(path),
                    staleness_status="FRESH",
                )
                indexed += 1
            except Exception as exc:
                console.print(f"  [red]Embed/upsert error {path}: {exc}[/red]")
                errors += 1

            progress.advance(task)

    console.print(f"\n[bold green]Done.[/bold green]")
    console.print(f"  Indexed  : {indexed}")
    console.print(f"  Skipped  : {skipped} (already exist)")
    if errors:
        console.print(f"  [red]Errors   : {errors}[/red]")
        sys.exit(1)


if __name__ == "__main__":
    main()
