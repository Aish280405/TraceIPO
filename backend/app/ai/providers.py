"""LLM provider adapters. Import this module ONLY from app/ai/gateway.py (enforced by a test).

Providers are interchangeable behind `LLMProvider`. A provider receives a `StructuredRequest` that only the
gateway can build, so text reaches it only after the restricted-document check. Real vs mock is explicit:
`is_mock` is carried onto every run and candidate, and `LLM_PROVIDER=mock` is refused in production.
"""

import random
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

import structlog

from app.ai.types import AIDisabledError, LLMProvider, ProviderError, StructuredRequest, StructuredResponse
from app.core.config import Settings

if TYPE_CHECKING:
    from app.ai.gateway import AIPayload

log = structlog.get_logger(__name__)


class DisabledProvider:
    name = "none"
    is_mock = False
    model_id = "none"

    def complete(self, payload: "AIPayload", instruction: str) -> str:
        raise AIDisabledError("No LLM provider is configured (LLM_PROVIDER=none)")

    def complete_structured(self, request: StructuredRequest) -> StructuredResponse:
        raise AIDisabledError("No LLM provider is configured (LLM_PROVIDER=none)")


# ---- AWS Bedrock -------------------------------------------------------------------------------------------
RETRYABLE_BEDROCK_CODES = {
    "ThrottlingException",
    "ModelTimeoutException",
    "ServiceUnavailableException",
    "InternalServerException",
    "ModelNotReadyException",
    "TooManyRequestsException",
}


class BedrockProvider:
    """Bedrock Runtime Converse API with a forced tool call, so the answer is a JSON object that matches
    the schema. Works with models that support Converse tool use and `toolChoice` (Anthropic Claude,
    Amazon Nova). Credentials come from the standard AWS chain (task or instance role in production)."""

    name = "bedrock"
    is_mock = False

    def __init__(
        self,
        region: str,
        model_id: str,
        *,
        max_attempts: int = 4,
        timeout_seconds: int = 120,
        client: Any = None,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.model_id = model_id
        self.region = region
        self.max_attempts = max(1, max_attempts)
        self._sleep = sleep
        if client is None:
            import boto3
            from botocore.config import Config

            client = boto3.client(
                "bedrock-runtime",
                region_name=region,
                config=Config(retries={"max_attempts": 1, "mode": "standard"}, connect_timeout=10, read_timeout=timeout_seconds),
            )  # we retry ourselves so every attempt is counted and logged
        self.client = client

    def complete(self, payload: "AIPayload", instruction: str) -> str:
        raise NotImplementedError("Only structured completion is used by the extraction engine")

    def _converse_args(self, req: StructuredRequest) -> dict[str, Any]:
        return {
            "modelId": self.model_id,
            "system": [{"text": req.system}],
            "messages": [{"role": "user", "content": [{"text": f"{req.instruction}\n\n{req.excerpts}"}]}],
            "inferenceConfig": {"maxTokens": req.max_tokens, "temperature": req.temperature},
            "toolConfig": {
                "tools": [
                    {
                        "toolSpec": {
                            "name": req.tool.name,
                            "description": req.tool.description,
                            "inputSchema": {"json": req.tool.input_schema},
                        }
                    }
                ],
                "toolChoice": {"tool": {"name": req.tool.name}},
            },
        }

    def complete_structured(self, request: StructuredRequest) -> StructuredResponse:
        from botocore.exceptions import BotoCoreError, ClientError, ConnectionError, ReadTimeoutError

        args = self._converse_args(request)
        last: ProviderError | None = None
        for attempt in range(1, self.max_attempts + 1):
            started = time.perf_counter()
            try:
                resp = self.client.converse(**args)
                return self._parse(resp, request, int((time.perf_counter() - started) * 1000))
            except ClientError as exc:
                code = exc.response.get("Error", {}).get("Code", "ClientError")
                last = ProviderError(code, exc.response.get("Error", {}).get("Message", str(exc))[:400], code in RETRYABLE_BEDROCK_CODES)
            except (ReadTimeoutError, ConnectionError) as exc:
                last = ProviderError("NetworkTimeout", str(exc)[:400], True)
            except BotoCoreError as exc:
                last = ProviderError(type(exc).__name__, str(exc)[:400], False)
            if not last.retryable or attempt == self.max_attempts:
                raise last
            delay = min(2 ** (attempt - 1), 20) + random.uniform(0, 0.5)
            log.warning("bedrock_retry", attempt=attempt, code=last.code, delay=round(delay, 2))
            self._sleep(delay)
        raise last or ProviderError("unknown", "no attempt was made")

    def _parse(self, resp: dict[str, Any], req: StructuredRequest, measured_ms: int) -> StructuredResponse:
        usage = resp.get("usage", {})
        stop = resp.get("stopReason")
        if stop == "max_tokens":
            raise ProviderError("truncated", "The model hit the output token limit before finishing the answer")
        for block in resp.get("output", {}).get("message", {}).get("content", []):
            tool_use = block.get("toolUse")
            if tool_use and tool_use.get("name") == req.tool.name and isinstance(tool_use.get("input"), dict):
                return StructuredResponse(
                    data=tool_use["input"],
                    input_tokens=int(usage.get("inputTokens", 0)),
                    output_tokens=int(usage.get("outputTokens", 0)),
                    latency_ms=int(resp.get("metrics", {}).get("latencyMs", measured_ms)),
                    model_id=self.model_id,
                    stop_reason=stop,
                )
        raise ProviderError("no_tool_call", f"The model did not call the required tool (stopReason={stop})")


# ---- selection ---------------------------------------------------------------------------------------------
_override: LLMProvider | None = None


def set_provider_override(provider: LLMProvider | None) -> None:
    """For automated tests only: force a provider regardless of settings. Not reachable from the API."""
    global _override
    _override = provider


def build_provider(settings: Settings) -> LLMProvider:
    if _override is not None:
        return _override
    if settings.llm_provider == "none":
        return DisabledProvider()
    if settings.llm_provider == "mock":
        from app.ai.mock_provider import MockProvider

        return MockProvider()
    if settings.llm_provider == "bedrock":
        return BedrockProvider(
            settings.bedrock_region,
            settings.bedrock_model_id,
            max_attempts=settings.bedrock_attempts,
            timeout_seconds=settings.bedrock_timeout_seconds,
        )
    raise ValueError(f"Unknown LLM provider: {settings.llm_provider}")
