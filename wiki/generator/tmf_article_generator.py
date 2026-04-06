"""TMForum article generator.

Fetches TMForum JSON Schema entity definitions from GitHub and generates
one markdown wiki article per entity, organized by domain folder.

Article paths in GCS:
  {Domain}/{EntityName}.md   e.g. Customer/Customer.md
  {Domain}/index.md          e.g. Customer/index.md
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING

from jinja2 import Environment, FileSystemLoader

if TYPE_CHECKING:
    from wiki.generator.gcs_writer import GCSWriter
    from wiki.generator.tmforum_client import TMFEntityMeta

log = logging.getLogger(__name__)

_TEMPLATES_DIR = Path(__file__).parent / "templates"

# Domains to import by default (all domains with schemas)
DEFAULT_DOMAINS = [
    "Analytics",
    "Common",
    "Customer",
    "Customer360",
    "EngagedParty",
    "Iot",
    "MarketingSales",
    "Product",
    "Resource",
    "Service",
]


class TMFArticleGenerator:
    """Generates wiki articles from TMForum Open API entity schemas."""

    def __init__(self, gcs: "GCSWriter", dry_run: bool = False):
        self._gcs = gcs
        self._dry_run = dry_run
        self._env = Environment(
            loader=FileSystemLoader(str(_TEMPLATES_DIR)),
            trim_blocks=True,
            lstrip_blocks=True,
            keep_trailing_newline=True,
        )

    def generate_entity(self, meta: "TMFEntityMeta") -> str:
        """Render markdown for a single entity. Returns the rendered string."""
        tmpl = self._env.get_template("entity.md.j2")
        return tmpl.render(
            name=meta.name,
            domain=meta.domain,
            description=meta.description,
            properties=meta.properties,
            parent_domain=meta.parent_domain,
            parent_name=meta.parent_name,
        )

    def generate_domain_index(self, domain: str, entities: list["TMFEntityMeta"]) -> str:
        """Generate an index.md listing all entities in a domain."""
        lines = [
            f"# {domain}",
            "",
            f"**TMForum domain** — {len(entities)} entities",
            "",
            "| Entity | Description |",
            "|--------|-------------|",
        ]
        for e in sorted(entities, key=lambda x: x.name):
            desc = (e.description or "").split(".")[0][:80]  # first sentence, truncated
            lines.append(f"| [[{domain}/{e.name}]] | {desc} |")
        return "\n".join(lines) + "\n"

    def run(
        self,
        domains: list[str] | None = None,
        entity_filter: str | None = None,
        force_refresh: bool = False,
    ) -> dict[str, int]:
        """
        Generate articles for all entities across the given domains.

        Returns stats: {"generated": N, "skipped": N, "errors": N}
        """
        from wiki.generator.tmforum_client import TMFForumClient

        client = TMFForumClient()
        domains_to_process = domains or DEFAULT_DOMAINS

        stats = {"generated": 0, "skipped": 0, "errors": 0}

        for domain in domains_to_process:
            log.info("Processing domain: %s", domain)
            try:
                entity_names = client.list_entities(domain)
            except Exception as exc:
                log.error("Failed to list entities for domain %s: %s", domain, exc)
                stats["errors"] += 1
                continue

            if entity_filter:
                entity_names = [n for n in entity_names if entity_filter.lower() in n.lower()]

            domain_entities: list["TMFEntityMeta"] = []

            for entity_name in entity_names:
                gcs_path = f"{domain}/{entity_name}.md"

                # Skip if exists and not force-refreshing
                if not force_refresh and not self._dry_run:
                    try:
                        if self._gcs.exists(gcs_path):
                            log.debug("Skipping %s (already exists)", gcs_path)
                            stats["skipped"] += 1
                            continue
                    except Exception:
                        pass  # if check fails, try to generate

                meta = client.fetch_entity(domain, entity_name)
                if meta is None:
                    stats["errors"] += 1
                    continue

                domain_entities.append(meta)

                markdown = self.generate_entity(meta)

                if self._dry_run:
                    print(f"\n{'='*60}")
                    print(f"DRY RUN: {gcs_path}")
                    print('='*60)
                    print(markdown[:1500])
                    if len(markdown) > 1500:
                        print(f"... ({len(markdown) - 1500} more chars)")
                else:
                    try:
                        self._gcs.write(gcs_path, markdown)
                        log.info("Wrote %s (%d bytes)", gcs_path, len(markdown))
                    except Exception as exc:
                        log.error("Failed to write %s: %s", gcs_path, exc)
                        stats["errors"] += 1
                        continue

                stats["generated"] += 1

            # Write domain index
            if domain_entities and not self._dry_run:
                index_path = f"{domain}/index.md"
                try:
                    self._gcs.write(index_path, self.generate_domain_index(domain, domain_entities))
                    log.info("Wrote index %s", index_path)
                except Exception as exc:
                    log.error("Failed to write domain index %s: %s", index_path, exc)

        return stats
