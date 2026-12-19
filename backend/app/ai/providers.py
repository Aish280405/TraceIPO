"""LLM provider adapters. Import this module ONLY from app/ai/gateway.py (enforced by a test).

Phase 2 ships no real provider: `llm_provider=none` disables AI. A real adapter (Anthropic, OpenAI,
Bedrock, ...) is added here later and receives only `AIPayload` objects, which only the gateway can create.
"""

from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from app.ai.gateway import AIPayload


class AIDisabledError(RuntimeError):
    pass


class LLMProvider(Protocol):
    name: str

    def complete(self, payload: "AIPayload", instruction: str) -> str: ...


class DisabledProvider:
    name = "none"

    def complete(self, payload: "AIPayload", instruction: str) -> str:
        raise AIDisabledError("No LLM provider is configured (LLM_PROVIDER=none)")


def build_provider(name: str) -> LLMProvider:
    if name == "none":
        return DisabledProvider()
    raise ValueError(f"Unknown LLM provider: {name}")
