"""
Configuration manifest (SOP 15.2). Missing or conflicting values are blocking errors; nothing is guessed.

A change edits ONE existing Contao record (explicit table + id, never a fuzzy name match) by setting named fields.
A field value is a literal, {"from_source": "<field on the old portal record>"} or {"value": "...", "widget": "hidden"}
(for picker widgets that keep their value in a hidden input; the value is always verified by read-back after saving).
Fields that change access, publication or identity can never be written by the agent (SOP 15.4).
"""

import re
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

ALLOWED_DO = {"page", "article", "themes", "news"}
ALLOWED_TABLES = {"tl_page", "tl_article", "tl_module", "tl_content", "tl_news", "tl_news_archive", "tl_layout"}
ALLOWED_ENVIRONMENTS = {"acceptance", "test"}   # production changes are never made by the agent

# SOP 13 / 14 / 15.4: roles, permissions, publication state and access rights are out of the agent's reach.
FORBIDDEN_FIELDS = {
    "published", "start", "stop", "invisible", "protected", "groups", "guests", "disable", "admin", "alwaysSave",
    "username", "password", "email", "permissions", "pagemounts", "filemounts", "modules", "themes", "pageid",
    # structure / environment: a different value on the new portal is expected and must never be copied
    "type", "dns", "pid", "id", "tstamp", "sorting",
}
SECRET_KEY = re.compile(r"pass(word)?|secret|token|credential|api[_-]?key", re.IGNORECASE)
_SLUG = re.compile(r"^[a-z0-9][a-z0-9_\-]{1,60}$")
_FIELD = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,60}$")
_SOP = re.compile(r"^\d{1,2}(\.\d{1,2}){0,2}$")


class RecordRef(BaseModel):
    model_config = ConfigDict(extra="forbid")
    do: str
    id: int = Field(ge=1, description="Explicit record id; the agent never infers ids from names or position.")
    table: Optional[str] = None
    label: str = Field("", max_length=120)

    @field_validator("do")
    @classmethod
    def _do(cls, v: str) -> str:
        if v not in ALLOWED_DO:
            raise ValueError(f"'do={v}' is not allowed (allowed: {', '.join(sorted(ALLOWED_DO))})")
        return v

    @field_validator("table")
    @classmethod
    def _table(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and v not in ALLOWED_TABLES:
            raise ValueError(f"table '{v}' is not allowed (allowed: {', '.join(sorted(ALLOWED_TABLES))})")
        return v


class InventoryView(BaseModel):
    """A read-only Contao list view to inventory on both portals (page tree, module list, article list...)."""
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=2, max_length=60)
    do: str
    table: Optional[str] = None
    id: Optional[int] = Field(None, ge=1, description="Parent id (e.g. the theme id for the module list).")

    @field_validator("do")
    @classmethod
    def _do(cls, v: str) -> str:
        if v not in ALLOWED_DO:
            raise ValueError(f"'do={v}' is not allowed")
        return v

    @field_validator("table")
    @classmethod
    def _table(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and v not in ALLOWED_TABLES:
            raise ValueError(f"table '{v}' is not allowed")
        return v


class Change(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    sop: str = Field(description="SOP section, e.g. '4.1'")
    title: str = Field(min_length=3, max_length=160)
    target: Optional[RecordRef] = None
    source: Optional[RecordRef] = None
    fields: Dict[str, Any] = Field(default_factory=dict)
    compare: Dict[str, str] = Field(default_factory=dict, description="target field -> source field; compared only, never written")
    depends_on: List[str] = Field(default_factory=list)
    manual: bool = False
    instructions: str = Field("", max_length=1000)

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        if not _SLUG.match(v):
            raise ValueError("id must be lowercase letters, digits, '-' or '_' (2-61 chars)")
        return v

    @field_validator("sop")
    @classmethod
    def _sop(cls, v: str) -> str:
        if not _SOP.match(v):
            raise ValueError("sop must look like '4' or '4.1'")
        return v

    @model_validator(mode="after")
    def _shape(self):
        if self.manual:
            if self.fields or self.compare or self.target:
                raise ValueError("a manual step must not define target/fields/compare (it is never executed by the agent)")
            if not self.instructions:
                raise ValueError("a manual step needs instructions for the human operator")
            return self
        if not self.target:
            raise ValueError("target (table + explicit id) is required")
        if not self.fields and not self.compare:
            raise ValueError("define fields to set and/or compare fields")
        for name, spec in self.fields.items():
            if not _FIELD.match(name):
                raise ValueError(f"invalid field name '{name}'")
            if name in FORBIDDEN_FIELDS:
                raise ValueError(f"field '{name}' can never be written by the agent (access/publication/identity)")
            if isinstance(spec, dict):
                keys = set(spec)
                if keys == {"from_source"}:
                    if not self.source:
                        raise ValueError(f"field '{name}' uses from_source but no source record is defined")
                    if not _FIELD.match(str(spec["from_source"])):
                        raise ValueError(f"invalid from_source field for '{name}'")
                elif keys == {"value", "widget"}:
                    if spec["widget"] != "hidden":
                        raise ValueError(f"field '{name}': only widget 'hidden' is supported")
                    if not isinstance(spec["value"], (str, int)) or isinstance(spec["value"], bool):
                        raise ValueError(f"field '{name}': hidden widget value must be a string or number")
                else:
                    raise ValueError(f"field '{name}': use a literal, {{'from_source': ...}} or {{'value': ..., 'widget': 'hidden'}}")
            elif not isinstance(spec, (str, int, bool)):
                raise ValueError(f"field '{name}': value must be text, number or true/false")
        for tf, sf in self.compare.items():
            if not self.source:
                raise ValueError("compare needs a source record")
            if not _FIELD.match(tf) or not _FIELD.match(sf):
                raise ValueError(f"invalid compare field '{tf}' -> '{sf}'")
        return self


class Manifest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    market: str = Field(min_length=2, max_length=20)
    environment: str
    ticket: str = Field("", max_length=60)
    approver: str = Field("", max_length=80)
    old_backend_url: str
    new_backend_url: str
    inventory_views: List[InventoryView] = Field(default_factory=list)
    changes: List[Change] = Field(min_length=1)

    @field_validator("market")
    @classmethod
    def _market(cls, v: str) -> str:
        if not re.match(r"^[A-Za-z0-9_\-]+$", v):
            raise ValueError("market must be letters/digits")
        return v.lower()

    @field_validator("environment")
    @classmethod
    def _env(cls, v: str) -> str:
        v = v.strip().lower()
        if v not in ALLOWED_ENVIRONMENTS:
            raise ValueError("environment must be 'acceptance' or 'test'. The agent never changes production (SOP 14/15.4).")
        return v

    @field_validator("old_backend_url", "new_backend_url")
    @classmethod
    def _url(cls, v: str) -> str:
        p = urlparse(v.strip())
        if p.scheme != "https" or not p.hostname:
            raise ValueError("backend URL must be an https:// URL")
        if p.username or p.password or p.query:
            raise ValueError("backend URL must not contain credentials or a query string")
        return v.strip().rstrip("/")

    @model_validator(mode="after")
    def _graph(self):
        old, new = urlparse(self.old_backend_url), urlparse(self.new_backend_url)
        if old.netloc.lower() == new.netloc.lower() and old.path == new.path:
            raise ValueError("old and new backend URLs are identical")
        ids = [c.id for c in self.changes]
        dupes = {i for i in ids if ids.count(i) > 1}
        if dupes:
            raise ValueError(f"duplicate change ids: {', '.join(sorted(dupes))}")
        known = set(ids)
        for c in self.changes:
            for d in c.depends_on:
                if d not in known:
                    raise ValueError(f"change '{c.id}' depends on unknown change '{d}'")
                if d == c.id:
                    raise ValueError(f"change '{c.id}' depends on itself")
        # The same target field must not be written by two changes (would hide a conflict).
        seen: Dict[Tuple[str, Optional[str], int, str], str] = {}
        for c in self.changes:
            if c.target:
                for f in c.fields:
                    key = (c.target.do, c.target.table, c.target.id, f)
                    if key in seen:
                        raise ValueError(f"conflict: '{c.id}' and '{seen[key]}' both set field '{f}' of the same record")
                    seen[key] = c.id
        ordered_changes(self)  # raises on cycles
        return self


def _sop_key(sop: str) -> Tuple[int, ...]:
    return tuple(int(x) for x in sop.split("."))


def ordered_changes(manifest: Manifest) -> List[Change]:
    """SOP order (section number), always after the changes they depend on (SOP 15.3 step 4)."""
    remaining = sorted(enumerate(manifest.changes), key=lambda t: (_sop_key(t[1].sop), t[0]))
    done: List[Change] = []
    done_ids = set()
    while remaining:
        for i, (_, c) in enumerate(remaining):
            if all(d in done_ids for d in c.depends_on):
                done.append(c)
                done_ids.add(c.id)
                remaining.pop(i)
                break
        else:
            raise ValueError("circular dependency between changes: " + ", ".join(c.id for _, c in remaining))
    return done


def _scan_for_secrets(node: Any, path: str = "") -> List[str]:
    found = []
    if isinstance(node, dict):
        for k, v in node.items():
            if SECRET_KEY.search(str(k)):
                found.append(f"{path}/{k}")
            found.extend(_scan_for_secrets(v, f"{path}/{k}"))
    elif isinstance(node, list):
        for i, v in enumerate(node):
            found.extend(_scan_for_secrets(v, f"{path}[{i}]"))
    return found


def validate_manifest(raw: Any) -> Tuple[Optional[Manifest], List[str]]:
    """Returns (manifest, errors). A manifest with any error must not be executed."""
    if not isinstance(raw, dict):
        return None, ["manifest must be a JSON object"]
    secrets = _scan_for_secrets(raw)
    if secrets:
        return None, [f"credential-like key not allowed in a manifest: {s} (credentials are entered per run, never stored)" for s in secrets]
    try:
        return Manifest.model_validate(raw), []
    except ValidationError as e:
        errors = []
        for err in e.errors():
            loc = ".".join(str(x) for x in err["loc"]) or "manifest"
            msg = err["msg"].replace("Value error, ", "")
            errors.append(f"{loc}: {msg}")
        return None, errors
