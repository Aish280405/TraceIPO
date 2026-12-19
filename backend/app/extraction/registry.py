"""The field registry: which fields exist, how they are read, and how they are checked.

Loaded from config/extraction/fields.yaml and validated with Pydantic, so a typo in the file fails at
startup instead of producing odd extractions. `digest()` fingerprints a group's definition and is part of
the cache key.
"""

import hashlib
import json
from functools import lru_cache
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, model_validator

from app.core.config import get_settings
from app.models.enums import DocumentType

FieldType = Literal["text", "integer", "decimal", "money", "percent", "date", "enum_text", "record"]
CanonicalUnit = Literal["inr_crore", "inr_per_share", "shares", "count", "percent", "ratio", "date", "text"]


class RecordField(BaseModel):
    key: str
    type: FieldType
    canonical_unit: CanonicalUnit = "text"
    allow_negative: bool = False
    description: str = ""


class FieldSpec(BaseModel):
    key: str
    label: str = ""
    type: FieldType
    canonical_unit: CanonicalUnit = "text"
    description: str = ""
    period: Literal["none", "required", "optional"] = "none"
    multiple: bool = False
    max_items: int = 1
    allow_negative: bool = False
    document_types: list[DocumentType] | None = None  # defaults to the group's
    record_fields: list[RecordField] = Field(default_factory=list)
    label_patterns: list[str] = Field(default_factory=list)  # deterministic mode

    @model_validator(mode="after")
    def _check(self) -> "FieldSpec":
        if self.type == "record" and not self.record_fields:
            raise ValueError(f"record field '{self.key}' needs record_fields")
        if self.multiple and self.max_items < 2:
            self.max_items = 10
        return self


class RetrievalSpec(BaseModel):
    max_pages: int = 10
    keywords: list[str] = Field(default_factory=list)
    headings: list[str] = Field(default_factory=list)
    table_hints: list[str] = Field(default_factory=list)
    always_pages: list[int] = Field(default_factory=list)  # 1-based pages always included (for example the cover)


class GroupSpec(BaseModel):
    key: str
    title: str
    mode: Literal["llm", "deterministic", "form"]
    document_types: list[DocumentType]
    retrieval: RetrievalSpec = Field(default_factory=RetrievalSpec)
    instructions: str = ""
    fields: list[FieldSpec]

    @model_validator(mode="after")
    def _check(self) -> "GroupSpec":
        if self.mode == "llm" and not self.retrieval.keywords:
            raise ValueError(f"llm group '{self.key}' needs retrieval keywords")
        for f in self.fields:
            if f.document_types is None:
                f.document_types = list(self.document_types)
            if self.mode == "deterministic" and not f.label_patterns:
                raise ValueError(f"deterministic field '{f.key}' needs label_patterns")
        return self

    def fields_for(self, doc_type: DocumentType) -> list[FieldSpec]:
        return [f for f in self.fields if doc_type in (f.document_types or [])]


class Registry(BaseModel):
    schema_version: str
    groups: list[GroupSpec]

    @model_validator(mode="after")
    def _unique(self) -> "Registry":
        group_keys = [g.key for g in self.groups]
        field_keys = [f.key for g in self.groups for f in g.fields]
        for kind, keys in (("group", group_keys), ("field", field_keys)):
            dupes = {k for k in keys if keys.count(k) > 1}
            if dupes:
                raise ValueError(f"duplicate {kind} keys: {sorted(dupes)}")
        return self

    def group(self, key: str) -> GroupSpec:
        for g in self.groups:
            if g.key == key:
                return g
        raise KeyError(key)

    def field(self, key: str) -> tuple[GroupSpec, FieldSpec]:
        for g in self.groups:
            for f in g.fields:
                if f.key == key:
                    return g, f
        raise KeyError(key)

    def digest(self, group_key: str) -> str:
        """Fingerprint of one group's definition plus the schema version."""
        payload = {"schema_version": self.schema_version, "group": self.group(group_key).model_dump(mode="json")}
        return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def load_registry_from(path: Path) -> Registry:
    return Registry.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


@lru_cache
def get_registry() -> Registry:
    return load_registry_from(get_settings().config_dir / "extraction" / "fields.yaml")
