"""The structured answer the model must give. Validated with Pydantic; the JSON schema sent to the model
is generated from the same classes, so the two cannot drift apart."""

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.ai.types import ToolSpec
from app.extraction.registry import FieldSpec, GroupSpec

TOOL_NAME = "record_extracted_fields"


class Evidence(BaseModel):
    model_config = ConfigDict(extra="ignore")
    page_number: int = Field(description="The page number shown in the excerpt header that contains the quote")
    quote: str = Field(min_length=1, max_length=2000, description="Text copied verbatim from that page")


class Item(BaseModel):
    model_config = ConfigDict(extra="ignore")
    raw_value: str | None = Field(default=None, description="The value exactly as printed, character for character")
    unit: str | None = Field(default=None, description="The unit or currency words exactly as printed, if any")
    period: str | None = Field(default=None, description="The period label exactly as printed, if any")
    record: dict[str, str | None] | None = Field(default=None, description="Cell values by field name, for row fields only")
    evidence: Evidence


class FieldResult(BaseModel):
    model_config = ConfigDict(extra="ignore")
    field_key: str
    found: bool
    not_found_reason: str | None = Field(default=None, max_length=300)
    items: list[Item] = Field(default_factory=list)


class GroupResponse(BaseModel):
    model_config = ConfigDict(extra="ignore")
    fields: list[FieldResult]


def _inline(node: Any, defs: dict[str, Any]) -> Any:
    """Resolve $ref pointers so the schema is self-contained (not every provider follows $defs)."""
    if isinstance(node, dict):
        if "$ref" in node:
            return _inline(defs[node["$ref"].split("/")[-1]], defs)
        return {k: _inline(v, defs) for k, v in node.items() if k != "$defs"}
    if isinstance(node, list):
        return [_inline(v, defs) for v in node]
    return node


def tool_spec(group: GroupSpec, fields: list[FieldSpec]) -> ToolSpec:
    schema = GroupResponse.model_json_schema()
    schema = _inline(schema, schema.get("$defs", {}))
    schema["properties"]["fields"]["items"]["properties"]["field_key"]["enum"] = [f.key for f in fields]
    schema.pop("title", None)
    return ToolSpec(
        name=TOOL_NAME,
        description=f"Record the values found in the document excerpts for the '{group.title}' fields. "
        "Return found=false and no items for any field the excerpts do not state.",
        input_schema=schema,
    )
