"""LLM adapter — abstracts over OpenRouter (dev) and Vertex AI (prod).

Used by article_generator.py to produce the 'description' and 'gotchas'
sections of table articles.
"""
from __future__ import annotations

import json
import logging
from typing import Any

from config import settings

log = logging.getLogger(__name__)

_OPENROUTER_BASE = "https://openrouter.ai/api/v1"
_DEFAULT_MODEL_OR = "anthropic/claude-sonnet-4-5"


JSON_TO_ARTICLE_PROMPT = """You are a technical documentation writer for a telecom data platform wiki.

Convert the following metadata JSON into a wiki article in markdown format.

Article type: {article_type}
Article name: {article_name}
Existing wiki articles (use [[name]] wikilink syntax when referencing these): {existing_tables}

Input JSON:
{json_input}

Rules:
- Start with exactly: # {article_name}
- For table: sections = Description, Columns (| Column | Type | Description | table), Usage Notes, Related Tables
- For context: sections = Purpose line, Status line, Tables Used (as [[wikilinks]]), Key Joins (| Left | Right | On | Type | table), Common Use Cases
- For concept: sections = Definition, Why it matters, Related Tables, Related Concepts
- Infer likely joins from column names ending in _id or _key that match existing article names
- Use [[article_name]] syntax only for names in the existing articles list
- Output the markdown article only — no explanation, no surrounding code fences
"""

ENTITY_EXTRACTION_PROMPT = """You are an expert at analysing natural language queries about telecom network data.

Extract the following from the query and return ONLY valid JSON:
{
  "domain_signals": [],       // e.g. ["RAN", "Core", "Transport"]
  "metrics": [],              // e.g. ["throughput", "handover_success_rate"]
  "table_nouns": [],          // e.g. ["cell", "session", "alarm"]
  "time_refs": [],            // e.g. ["last week", "yesterday", "last 24 hours"]
  "dimensions": []            // e.g. ["region", "vendor", "site"]
}
"""

TABLE_DESCRIPTION_PROMPT = """You are a senior telecom data analyst writing internal wiki documentation for a BigQuery table.

Table ID: {table_id}
Dataset: {dataset}
Existing BQ description: {bq_description}

Schema:
{schema_text}

Sample statistics:
{stats_text}

Generate the following and return ONLY valid JSON with these exact keys:
{{
  "description": "2-4 sentence description of what this table contains, written for a data analyst. Mention what events/measurements it represents and what the grain is.",
  "gotchas": ["bullet 1", "bullet 2", "bullet 3"],
  "common_queries": ["query question 1", "query question 2", "query question 3"],
  "business_rules": ["rule 1", "rule 2"]
}}

For gotchas: focus on data quality issues, lag, NULL semantics, format changes, and join quirks.
For business rules: filters that should always be applied, required joins, normalization steps.
"""


def _schema_text(columns: list[dict]) -> str:
    lines = []
    for col in columns:
        null_info = f"null_rate={col.get('null_rate', 'unknown')}"
        range_info = ""
        if col.get("min_val") is not None:
            range_info = f", range=[{col['min_val']}, {col['max_val']}]"
        distinct = f", distinct≈{col['distinct_count']}" if col.get("distinct_count") else ""
        lines.append(f"  {col['name']} ({col['type']}, {null_info}{range_info}{distinct}): {col.get('description', '')}")
    return "\n".join(lines)


class LLMAdapter:
    def __init__(self):
        if settings.llm_provider == "openrouter":
            from openai import OpenAI  # lazy import
            self._client = OpenAI(
                api_key=settings.openrouter_api_key,
                base_url=_OPENROUTER_BASE,
            )
            self._model = _DEFAULT_MODEL_OR
        else:
            import anthropic  # lazy import
            self._client = anthropic.AnthropicVertex(
                project_id=settings.vertex_project_id,
                region=settings.vertex_location,
            )
            self._model = "claude-sonnet@20241022"

    def generate_table_content(
        self,
        table_id: str,
        dataset: str,
        bq_description: str,
        columns: list[dict],    # [{name, type, null_rate, min_val, max_val, distinct_count, description}]
    ) -> dict[str, Any]:
        """
        Returns dict with keys: description, gotchas, common_queries, business_rules
        Falls back to empty stubs if LLM call fails.
        """
        prompt = TABLE_DESCRIPTION_PROMPT.format(
            table_id=table_id,
            dataset=dataset,
            bq_description=bq_description or "None",
            schema_text=_schema_text(columns),
            stats_text=f"Approx {len(columns)} columns sampled.",
        )
        try:
            result = self._chat(prompt)
            return json.loads(result)
        except Exception as exc:
            log.warning("LLM call failed for %s: %s — using empty stubs", table_id, exc)
            return {
                "description": bq_description or f"Table {table_id} in dataset {dataset}.",
                "gotchas": [],
                "common_queries": [],
                "business_rules": [],
            }

    def extract_entities_from_query(self, nl_query: str) -> dict[str, list[str]]:
        """Extract domain signals, metrics, table nouns, time refs from a NL query."""
        prompt = ENTITY_EXTRACTION_PROMPT + f"\n\nQuery: {nl_query}"
        try:
            result = self._chat(prompt)
            return json.loads(result)
        except Exception as exc:
            log.warning("Entity extraction failed: %s", exc)
            return {"domain_signals": [], "metrics": [], "table_nouns": [], "time_refs": [], "dimensions": []}

    def transform_json_to_article(
        self,
        json_input: str,
        article_type: str,
        article_name: str,
        existing_tables: list[str],
    ) -> str:
        """Transform arbitrary metadata JSON into a wiki markdown article."""
        prompt = JSON_TO_ARTICLE_PROMPT.format(
            article_type=article_type,
            article_name=article_name,
            existing_tables=", ".join(existing_tables[:80]),
            json_input=json_input[:5000],
        )
        try:
            return self._chat_text(prompt)
        except Exception as exc:
            log.warning("AI transform failed for %s: %s", article_name, exc)
            return f"# {article_name}\n\n*AI transformation failed: {exc}*\n"

    def _chat(self, user_message: str) -> str:
        if settings.llm_provider == "openrouter":
            response = self._client.chat.completions.create(
                model=self._model,
                messages=[{"role": "user", "content": user_message}],
                temperature=0.2,
                max_tokens=1024,
                response_format={"type": "json_object"},
            )
            return response.choices[0].message.content or "{}"
        else:
            response = self._client.messages.create(
                model=self._model,
                max_tokens=1024,
                messages=[{"role": "user", "content": user_message}],
            )
            return response.content[0].text

    def _chat_text(self, user_message: str) -> str:
        """Chat without JSON response format — for free-form markdown output."""
        if settings.llm_provider == "openrouter":
            response = self._client.chat.completions.create(
                model=self._model,
                messages=[{"role": "user", "content": user_message}],
                temperature=0.3,
                max_tokens=2048,
            )
            return response.choices[0].message.content or ""
        else:
            response = self._client.messages.create(
                model=self._model,
                max_tokens=2048,
                messages=[{"role": "user", "content": user_message}],
            )
            return response.content[0].text
