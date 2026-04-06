"""CLI entrypoint for TMForum entity article generation.

Fetches JSON Schema definitions from the TMForum Open API GitHub repository
and generates one wiki article per entity.

Usage:
    python -m wiki.generator.run_tmf                          # all domains
    python -m wiki.generator.run_tmf --domain Customer        # one domain
    python -m wiki.generator.run_tmf --domain Customer --dry-run
    python -m wiki.generator.run_tmf --entity Customer        # one entity across all domains
    python -m wiki.generator.run_tmf --force-refresh          # regenerate existing
"""
from __future__ import annotations

import logging
import sys

import click
from rich.console import Console
from rich.progress import Progress, SpinnerColumn, TextColumn

from wiki.generator.gcs_writer import GCSWriter
from wiki.generator.tmf_article_generator import DEFAULT_DOMAINS, TMFArticleGenerator
from wiki.generator.tmforum_client import TMFForumClient

console = Console()
logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
log = logging.getLogger(__name__)


@click.command()
@click.option(
    "--domain",
    default=None,
    help=f"Generate one domain only. Available: {', '.join(DEFAULT_DOMAINS)}",
)
@click.option(
    "--entity",
    default=None,
    help="Filter entities by name (case-insensitive substring match)",
)
@click.option(
    "--dry-run",
    is_flag=True,
    help="Print generated markdown to stdout, don't write to GCS",
)
@click.option(
    "--force-refresh",
    is_flag=True,
    help="Regenerate even if articles already exist in GCS",
)
@click.option(
    "--list-domains",
    is_flag=True,
    help="Print available domains and exit",
)
def main(
    domain: str | None,
    entity: str | None,
    dry_run: bool,
    force_refresh: bool,
    list_domains: bool,
) -> None:
    if list_domains:
        console.print("[bold]Fetching available domains from GitHub...[/bold]")
        client = TMFForumClient()
        domains = client.list_domains()
        for d in domains:
            count = len(client.list_entities(d))
            console.print(f"  {d:20s} ({count} entities)")
        return

    domains_to_process = [domain] if domain else DEFAULT_DOMAINS

    console.print("[bold]Telcopedia TMForum Article Generator[/bold]")
    console.print(f"  Domains : [cyan]{', '.join(domains_to_process)}[/cyan]")
    if entity:
        console.print(f"  Filter  : [cyan]{entity}[/cyan]")
    if dry_run:
        console.print("  [yellow]DRY RUN — nothing will be written[/yellow]")
    if force_refresh:
        console.print("  [yellow]FORCE REFRESH — regenerating existing articles[/yellow]")

    gcs = None if dry_run else GCSWriter()
    if gcs is None:
        # Provide a no-op GCS writer for dry-run
        class _DryRunGCS:
            bucket_name = "dry-run"
            def exists(self, path: str) -> bool: return False
            def write(self, path: str, content: str) -> None: pass
            def list_prefix(self, prefix: str) -> list[str]: return []
        gcs = _DryRunGCS()  # type: ignore[assignment]

    generator = TMFArticleGenerator(gcs=gcs, dry_run=dry_run)

    # Build list of (domain, entity_name) pairs up front so we can show progress
    client = TMFForumClient()
    work_items: list[tuple[str, str]] = []

    console.print("\nFetching entity lists from GitHub...")
    for d in domains_to_process:
        try:
            names = client.list_entities(d)
            if entity:
                names = [n for n in names if entity.lower() in n.lower()]
            for n in names:
                work_items.append((d, n))
        except Exception as exc:
            console.print(f"  [red]Error listing {d}: {exc}[/red]")

    console.print(f"  Found [cyan]{len(work_items)}[/cyan] entities to process\n")

    generated = 0
    skipped = 0
    errors = 0

    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        console=console,
    ) as progress:
        task = progress.add_task("Generating...", total=len(work_items))

        domain_entities: dict[str, list] = {}

        for d, entity_name in work_items:
            gcs_path = f"{d}/{entity_name}.md"
            progress.update(task, description=f"[cyan]{d}/{entity_name}[/cyan]")

            # Skip check
            if not force_refresh and not dry_run:
                try:
                    if gcs.exists(gcs_path):
                        skipped += 1
                        progress.advance(task)
                        continue
                except Exception:
                    pass

            meta = client.fetch_entity(d, entity_name)
            if meta is None:
                errors += 1
                progress.advance(task)
                continue

            domain_entities.setdefault(d, []).append(meta)
            markdown = generator.generate_entity(meta)

            if dry_run:
                console.print(f"\n[dim]{'='*60}[/dim]")
                console.print(f"[bold]{gcs_path}[/bold]")
                console.print(f"[dim]{'='*60}[/dim]")
                console.print(markdown[:1200])
                if len(markdown) > 1200:
                    console.print(f"[dim]... ({len(markdown) - 1200} more chars)[/dim]")
                generated += 1
            else:
                try:
                    gcs.write(gcs_path, markdown)
                    generated += 1
                except Exception as exc:
                    console.print(f"  [red]Write error {gcs_path}: {exc}[/red]")
                    errors += 1

            progress.advance(task)

        # Write domain indexes
        if not dry_run:
            for d, entities in domain_entities.items():
                index_path = f"{d}/index.md"
                try:
                    gcs.write(index_path, generator.generate_domain_index(d, entities))
                except Exception as exc:
                    console.print(f"  [red]Index write error {index_path}: {exc}[/red]")

    # Summary
    console.print(f"\n[bold green]Done.[/bold green]")
    if not dry_run:
        console.print(f"  Generated : {generated}")
        console.print(f"  Skipped   : {skipped} (already exist, use --force-refresh)")
    if errors:
        console.print(f"  [red]Errors : {errors}[/red]")
        sys.exit(1)


if __name__ == "__main__":
    main()
