"""Index builder — maintains all index.md files in GCS.

Called after every article generation to keep navigation current.
"""
from __future__ import annotations

import datetime
import logging
from dataclasses import dataclass

from wiki.generator.gcs_writer import GCSWriter

log = logging.getLogger(__name__)


@dataclass
class TableEntry:
    table_id: str
    domain: str
    description: str
    staleness_status: str
    contexts: list[str]


@dataclass
class ContextEntry:
    context_id: str
    name: str
    domain: str
    table_count: int
    owner_team: str


class IndexBuilder:
    def __init__(self, gcs: GCSWriter):
        self._gcs = gcs

    # ── Master index.md ──────────────────────────────────────────────────────

    def rebuild_master_index(
        self,
        tables: list[TableEntry],
        contexts: list[ContextEntry],
        recent_changes: list[dict] | None = None,
    ) -> None:
        stale_count = sum(1 for t in tables if t.staleness_status != "FRESH")
        lines = [
            "# Telcopedia — Telecom Data Asset Wiki",
            "",
            "## Quick Navigation",
            "- [[contexts/index]] — Browse by use case",
        ]
        # Domain links
        domains = sorted({t.domain for t in tables if t.domain})
        if domains:
            lines.append("- " + " | ".join(f"[[domains/{d.lower()}]]" for d in domains))
        lines += [
            f"- [[tables/index]] — All {len(tables)} tables",
            "- [[concepts/index]] — Business metrics & KPIs",
            "",
            "## Contexts (Use-Case Groupings)",
            "",
            "| Context | Tables | Primary Domain | Owner |",
            "|---------|--------|----------------|-------|",
        ]
        for ctx in contexts:
            lines.append(
                f"| [[contexts/{ctx.context_id}]] | {ctx.table_count} | {ctx.domain} | {ctx.owner_team} |"
            )

        lines += ["", "## Recent Changes", ""]
        if recent_changes:
            for change in recent_changes[:10]:
                lines.append(f"- {change['date']}: [[{change['path']}]] — {change['note']}")
        else:
            lines.append("- *No recent changes recorded.*")

        lines += [
            "",
            "## System Health",
            "",
            f"- Stale articles: {stale_count} (see [[_meta/staleness_report]])",
            f"- Total tables indexed: {len(tables)}",
            f"- Total contexts: {len(contexts)}",
            f"- Index last rebuilt: {datetime.datetime.utcnow().strftime('%Y-%m-%d %H:%M UTC')}",
            "",
        ]
        self._gcs.write("index.md", "\n".join(lines))
        log.info("Rebuilt master index.md (%d tables, %d contexts)", len(tables), len(contexts))

    # ── tables/index.md ──────────────────────────────────────────────────────

    def rebuild_tables_index(self, tables: list[TableEntry]) -> None:
        by_domain: dict[str, list[TableEntry]] = {}
        for t in tables:
            by_domain.setdefault(t.domain or "unknown", []).append(t)

        lines = [
            "# Tables Index",
            "",
            f"*{len(tables)} total tables | Last updated: {datetime.date.today()}*",
            "",
        ]
        for domain in sorted(by_domain):
            lines += [f"## {domain}", ""]
            lines += ["| Table | Description | Staleness | Contexts |", "|-------|-------------|-----------|----------|"]
            for t in sorted(by_domain[domain], key=lambda x: x.table_id):
                ctx_links = ", ".join(f"[[contexts/{c}]]" for c in t.contexts)
                desc_short = (t.description[:70] + "…") if len(t.description) > 70 else t.description
                lines.append(
                    f"| [[{t.table_id}]] | {desc_short} | {t.staleness_status} | {ctx_links or '—'} |"
                )
            lines.append("")

        self._gcs.write("tables/index.md", "\n".join(lines))

    # ── contexts/index.md ────────────────────────────────────────────────────

    def rebuild_contexts_index(self, contexts: list[ContextEntry]) -> None:
        lines = [
            "# Contexts Index",
            "",
            "*Contexts group tables by use case. Each context is a named collection of tables that together answer a family of business questions.*",
            "",
            "| Context | Domain | Tables | Owner |",
            "|---------|--------|--------|-------|",
        ]
        for ctx in sorted(contexts, key=lambda c: c.domain + c.name):
            lines.append(
                f"| [[contexts/{ctx.context_id}]] | {ctx.domain} | {ctx.table_count} | {ctx.owner_team} |"
            )
        lines.append("")
        self._gcs.write("contexts/index.md", "\n".join(lines))

    # ── concepts/index.md ────────────────────────────────────────────────────

    def rebuild_concepts_index(self, concepts: list[dict]) -> None:
        lines = [
            "# Concepts Index",
            "",
            "| Concept | Domain | Formula |",
            "|---------|--------|---------|",
        ]
        for c in sorted(concepts, key=lambda x: x.get("name", "")):
            formula_short = (c.get("formula", "")[:60] + "…") if len(c.get("formula", "")) > 60 else c.get("formula", "—")
            lines.append(f"| [[concepts/{c['concept_id']}]] | {c.get('domain', '—')} | `{formula_short}` |")
        lines.append("")
        self._gcs.write("concepts/index.md", "\n".join(lines))

    # ── _meta/ reports ───────────────────────────────────────────────────────

    def write_staleness_report(self, stale_tables: list[dict]) -> None:
        lines = [
            "# Staleness Report",
            f"*Generated: {datetime.datetime.utcnow().strftime('%Y-%m-%d %H:%M UTC')}*",
            "",
            f"**{len(stale_tables)} articles require attention.**",
            "",
            "| Table | Status | Flagged At | Affected Joins |",
            "|-------|--------|------------|----------------|",
        ]
        for t in stale_tables:
            lines.append(
                f"| [[{t['table_id']}]] | {t['status']} | {t.get('flagged_at', '—')} | {t.get('affected_joins', 0)} |"
            )
        lines.append("")
        self._gcs.write("_meta/staleness_report.md", "\n".join(lines))

    def write_reliability_leaderboard(self, join_scores: list[dict]) -> None:
        sorted_scores = sorted(join_scores, key=lambda j: j.get("reliability_score", 0))
        bottom = sorted_scores[:10]
        top = sorted_scores[-10:][::-1]

        lines = [
            "# Join Reliability Leaderboard",
            f"*Generated: {datetime.datetime.utcnow().strftime('%Y-%m-%d %H:%M UTC')}*",
            "",
            "## Top 10 (most reliable)",
            "",
            "| Join Path | Score | Validated | Last Validated |",
            "|-----------|-------|-----------|----------------|",
        ]
        for j in top:
            lines.append(
                f"| [[{j['join_id']}]] | {j['reliability_score']:.1%} | {j['validated_count']} | {j.get('last_validated', '—')} |"
            )

        lines += [
            "",
            "## Bottom 10 (lowest reliability — review needed)",
            "",
            "| Join Path | Score | Validated | Last Validated |",
            "|-----------|-------|-----------|----------------|",
        ]
        for j in bottom:
            lines.append(
                f"| [[{j['join_id']}]] | {j['reliability_score']:.1%} | {j['validated_count']} | {j.get('last_validated', '—')} |"
            )
        lines.append("")
        self._gcs.write("_meta/reliability_scores.md", "\n".join(lines))
