"""Plain types shared by the gateway, providers and extraction code. No SDKs and no provider construction here,
so any module may import this one. Provider classes live in app/ai/providers.py (gateway-only)."""

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from app.ai.gateway import AIPayload


class AIDisabledError(RuntimeError):
    pass


class ProviderError(Exception):
    """A model request failed. `retryable` says whether trying again can help."""

    def __init__(self, code: str, message: str, retryable: bool = False):
        super().__init__(message)
        self.code, self.message, self.retryable = code, message, retryable


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_schema: dict[str, Any]


@dataclass
class StructuredRequest:
    system: str
    instruction: str  # trusted: written by us, contains no document text
    excerpts: str  # untrusted document text, already sanitised and delimited by the gateway
    tool: ToolSpec
    max_tokens: int
    temperature: float
    payload: "AIPayload"
    field_keys: list[str] = field(default_factory=list)
    field_specs: list[dict[str, Any]] = field(default_factory=list)  # lets the mock know what was asked for


@dataclass
class StructuredResponse:
    data: dict[str, Any]
    input_tokens: int
    output_tokens: int
    latency_ms: int
    model_id: str
    stop_reason: str | None = None


class LLMProvider(Protocol):
    name: str
    is_mock: bool
    model_id: str

    def complete(self, payload: "AIPayload", instruction: str) -> str: ...

    def complete_structured(self, request: StructuredRequest) -> StructuredResponse: ...
