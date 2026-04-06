"""CLI entrypoint for wiki article generation.

Usage:
    python -m wiki.generator.run --dataset thelook_ecommerce
    python -m wiki.generator.run --dataset thelook_ecommerce --table orders
    python -m wiki.generator.run --dataset thelook_ecommerce --force-refresh
"""
from __future__ import annotations

import logging
import sys

import click
from rich.console import Console
from rich.progress import Progress, SpinnerColumn, TextColumn
from rich.table import Table as RichTable

from config import settings
from wiki.generator.article_generator import ArticleGenerator
from wiki.generator.bq_client import BigQueryClient
from wiki.generator.embedder import Embedder
from wiki.generator.gcs_writer import GCSWriter
from wiki.generator.index_builder import IndexBuilder, TableEntry
from wiki.generator.llm_adapter import LLMAdapter

console = Console()
logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
log = logging.getLogger(__name__)


@click.command()
@click.option("--project", default=None, help="BigQuery project ID (default: from config)")
@click.option("--dataset", default=None, help="BigQuery dataset (default: from config)")
@click.option("--table", default=None, help="Generate article for a single table only")
@click.option("--domain", default="unknown", help="Domain label for generated articles (RAN/Core/Transport)")
@click.option("--force-refresh", is_flag=True, help="Regenerate even if article already exists in GCS")
@click.option("--dry-run", is_flag=True, help="Generate markdown but don't write to GCS or graph")
def main(
    project: str | None,
    dataset: str | None,
    table: str | None,
    domain: str,
    force_refresh: bool,
    dry_run: bool,
) -> None:
    project = project or settings.bq_project_id
    dataset = dataset or settings.bq_dataset

    console.print(f"[bold]Telcopedia Article Generator[/bold]")
    console.print(f"  Source: [cyan]{project}.{dataset}[/cyan]")
    console.print(f"  Domain: [cyan]{domain}[/cyan]")
    if dry_run:
        console.print("  [yellow]DRY RUN — nothing will be written[/yellow]")

    bq = BigQueryClient(project=project, dataset=dataset)
    gcs = GCSWriter()
    llm = LLMAdapter()
    embedder = None if dry_run else Embedder()

    generator = ArticleGenerator(
        bq_client=bq,
        gcs_writer=gcs,
        llm=llm,
        embedder=embedder,
    )
    index_builder = IndexBuilder(gcs=gcs)

    # Determine which tables to process
    if table:
        tables_to_process = [table]
        console.print(f"  Tables: [cyan]{table}[/cyan] (single)")
    else:
        console.print("  Fetching table list from BigQuery...")
        tables_to_process = bq.list_tables()
        console.print(f"  Tables: [cyan]{len(tables_to_process)}[/cyan] total")

    results = []
    errors = []

    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        console=console,
    ) as progress:
        task = progress.add_task("Generating articles...", total=len(tables_to_process))

        for tbl_id in tables_to_process:
            progress.update(task, description=f"Generating: [cyan]{tbl_id}[/cyan]")
            try:
                if not force_refresh and not dry_run:
                    gcs_path = f"wiki/tables/{tbl_id}.md"
                    if gcs.exists(gcs_path):
                        log.info("Skipping %s — article already exists", tbl_id)
                        progress.advance(task)
                        continue

                article = generator.generate_table_article(
                    table_id=tbl_id,
                    dataset=dataset,
                    force_refresh=force_refresh,
                    domain=domain,
                )
                if dry_run:
                    console.print(f"\n[dim]--- {tbl_id} (dry run) ---[/dim]")
                    console.print(article.markdown[:500] + "…")
                else:
                    results.append(article)
            except Exception as exc:
                log.error("Failed to generate article for %s: %s", tbl_id, exc)
                errors.append({"table_id": tbl_id, "error": str(exc)})
            finally:
                progress.advance(task)

    # Rebuild index files
    if results and not dry_run:
        console.print("\n[bold]Rebuilding index files...[/bold]")
        table_entries = [
            TableEntry(
                table_id=r.table_id,
                domain=r.node_metadata.get("domain", "unknown"),
                description=r.markdown.split("\n\n")[1][:120] if "\n\n" in r.markdown else "",
                staleness_status="FRESH",
                contexts=[],
            )
            for r in results
        ]
        index_builder.rebuild_tables_index(table_entries)
        index_builder.rebuild_master_index(table_entries, contexts=[])

    # Summary
    console.print(f"\n[bold green]Done.[/bold green]")
    console.print(f"  Generated: {len(results)} articles")
    if errors:
        console.print(f"  [red]Errors: {len(errors)}[/red]")
        err_table = RichTable("Table", "Error")
        for e in errors:
            err_table.add_row(e["table_id"], e["error"][:80])
        console.print(err_table)
        sys.exit(1)


if __name__ == "__main__":
    main()
