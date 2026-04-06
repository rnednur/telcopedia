"""TMForum Open API schema client.

Fetches JSON Schema files from the tmforum-apis/Open_Api_And_Data_Model GitHub
repository and parses them into structured dataclasses used to generate wiki
articles.

No third-party dependencies — uses only stdlib urllib.
"""
from __future__ import annotations

import json
import logging
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field

log = logging.getLogger(__name__)

_GH_API = "https://api.github.com/repos/tmforum-apis/Open_Api_And_Data_Model/contents"
_RAW_BASE = "https://raw.githubusercontent.com/tmforum-apis/Open_Api_And_Data_Model/master"
_RETRY_DELAY = 1.5  # seconds between GitHub API calls to avoid rate-limiting


# ── Dataclasses ───────────────────────────────────────────────────────────────

@dataclass
class TMFProperty:
    name: str
    type: str               # "string", "integer", "boolean", "number", "object", "array", or entity name
    description: str
    required: bool
    ref_domain: str | None  # e.g. "Customer" — set when property is a $ref
    ref_name: str | None    # e.g. "CreditProfile"
    is_array: bool = False  # True when type is "array" wrapping a $ref or primitive


@dataclass
class TMFEntityMeta:
    name: str
    domain: str
    description: str
    properties: list[TMFProperty] = field(default_factory=list)
    parent_domain: str | None = None   # from allOf[0].$ref
    parent_name: str | None = None
    required_fields: list[str] = field(default_factory=list)


# ── Client ────────────────────────────────────────────────────────────────────

class TMFForumClient:
    """Fetches and parses TMForum JSON Schema entity definitions from GitHub."""

    def __init__(self, rate_limit: bool = True):
        self._rate_limit = rate_limit
        self._cache: dict[str, object] = {}

    # ── Public API ────────────────────────────────────────────────────────────

    def list_domains(self) -> list[str]:
        """Return list of schema domain names (folder names under /schemas/)."""
        entries = self._gh_api("schemas")
        return sorted(
            e["name"]
            for e in entries
            if e["type"] == "dir"
        )

    def list_entities(self, domain: str) -> list[str]:
        """Return list of entity names (without .schema.json) in a domain."""
        entries = self._gh_api(f"schemas/{domain}")
        names = []
        for e in entries:
            if e["type"] == "file" and e["name"].endswith(".schema.json"):
                names.append(e["name"].replace(".schema.json", ""))
        return sorted(names)

    def fetch_entity(self, domain: str, entity_name: str) -> TMFEntityMeta | None:
        """Download and parse a single entity schema. Returns None on error."""
        url = f"{_RAW_BASE}/schemas/{domain}/{entity_name}.schema.json"
        cache_key = f"{domain}/{entity_name}"
        if cache_key in self._cache:
            return self._cache[cache_key]  # type: ignore[return-value]
        try:
            raw = self._get(url)
            schema = json.loads(raw)
        except Exception as exc:
            log.warning("Could not fetch %s/%s: %s", domain, entity_name, exc)
            return None
        meta = self._parse_schema(schema, domain, entity_name)
        self._cache[cache_key] = meta
        return meta

    # ── Parsing ───────────────────────────────────────────────────────────────

    def _parse_schema(self, schema: dict, domain: str, entity_name: str) -> TMFEntityMeta:
        """Parse a JSON Schema dict into a TMFEntityMeta."""
        # The entity definition lives under definitions.<EntityName>
        defs = schema.get("definitions", {})
        entity_def = defs.get(entity_name, {})
        if not entity_def:
            # Some files have the definition at root level
            entity_def = schema

        description = (
            entity_def.get("description", "")
            or schema.get("description", "")
        ).strip()

        required_fields: list[str] = entity_def.get("required", [])

        # Parse properties
        props_raw = entity_def.get("properties", {})
        properties: list[TMFProperty] = []
        for prop_name, prop_def in props_raw.items():
            prop = self._parse_property(prop_name, prop_def, set(required_fields), domain)
            properties.append(prop)

        # Parse parent from allOf
        parent_domain: str | None = None
        parent_name: str | None = None
        all_of = entity_def.get("allOf", [])
        for entry in all_of:
            ref = entry.get("$ref", "")
            if ref:
                pd, pn = self._parse_ref(ref, domain)
                if pn and pn != entity_name:  # skip self-references
                    parent_domain = pd
                    parent_name = pn
                    break

        return TMFEntityMeta(
            name=entity_name,
            domain=domain,
            description=description,
            properties=properties,
            parent_domain=parent_domain,
            parent_name=parent_name,
            required_fields=required_fields,
        )

    def _parse_property(
        self, name: str, prop_def: dict, required_set: set[str], domain: str
    ) -> TMFProperty:
        """Parse a single property definition."""
        description = prop_def.get("description", "").strip()
        required = name in required_set
        is_array = prop_def.get("type") == "array"

        # Direct $ref
        direct_ref = prop_def.get("$ref", "")
        if direct_ref:
            ref_domain, ref_name = self._parse_ref(direct_ref, domain)
            return TMFProperty(
                name=name,
                type=ref_name or "object",
                description=description,
                required=required,
                ref_domain=ref_domain,
                ref_name=ref_name,
                is_array=False,
            )

        # Array with items.$ref
        if is_array:
            items = prop_def.get("items", {})
            items_ref = items.get("$ref", "")
            if items_ref:
                ref_domain, ref_name = self._parse_ref(items_ref, domain)
                return TMFProperty(
                    name=name,
                    type=ref_name or "object",
                    description=description,
                    required=required,
                    ref_domain=ref_domain,
                    ref_name=ref_name,
                    is_array=True,
                )
            # Array of primitives
            items_type = items.get("type", "object")
            return TMFProperty(
                name=name,
                type=f"array of {items_type}",
                description=description,
                required=required,
                ref_domain=None,
                ref_name=None,
                is_array=True,
            )

        # Scalar type
        scalar_type = prop_def.get("type", "string")
        enum_vals = prop_def.get("enum", [])
        if enum_vals:
            scalar_type = "enum: " + ", ".join(f"`{v}`" for v in enum_vals[:6])
            if len(enum_vals) > 6:
                scalar_type += ", …"

        return TMFProperty(
            name=name,
            type=scalar_type,
            description=description,
            required=required,
            ref_domain=None,
            ref_name=None,
            is_array=False,
        )

    # ── Ref parsing ───────────────────────────────────────────────────────────

    def _parse_ref(self, ref: str, current_domain: str) -> tuple[str | None, str | None]:
        """
        Parse a $ref string into (domain, entity_name).

        Handles patterns:
          "../Product/Product.schema.json#Product"   → ("Product", "Product")
          "CreditProfile.schema.json#CreditProfile"  → (current_domain, "CreditProfile")
          "#CreditProfile"                            → (current_domain, "CreditProfile")
        """
        if not ref:
            return None, None

        # Fragment-only ref: "#EntityName"
        if ref.startswith("#"):
            name = ref.lstrip("#")
            return (current_domain, name) if name else (None, None)

        # Strip leading ../
        ref = re.sub(r"^\.\./", "", ref)

        # Split path and fragment
        path_part = ref.split("#")[0]  # e.g. "Product/Product.schema.json"
        parts = path_part.split("/")

        if len(parts) >= 2:
            domain = parts[0]
            filename = parts[1]
        else:
            domain = current_domain
            filename = parts[0]

        # Strip .schema.json
        entity_name = filename.replace(".schema.json", "")
        return domain, entity_name

    # ── HTTP helpers ──────────────────────────────────────────────────────────

    def _gh_api(self, path: str) -> list[dict]:
        """Fetch a GitHub API directory listing."""
        url = f"{_GH_API}/{path}"
        if url in self._cache:
            return self._cache[url]  # type: ignore[return-value]
        raw = self._get(url)
        result = json.loads(raw)
        self._cache[url] = result
        return result

    def _get(self, url: str) -> bytes:
        """HTTP GET with minimal retry logic."""
        if self._rate_limit:
            time.sleep(0.1)  # gentle rate limiting
        req = urllib.request.Request(url, headers={"User-Agent": "telcowiki/1.0"})
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                return resp.read()
        except urllib.error.HTTPError as exc:
            if exc.code == 403:
                log.warning("GitHub rate limit hit, waiting 60s …")
                time.sleep(60)
                with urllib.request.urlopen(req, timeout=15) as resp:
                    return resp.read()
            raise
