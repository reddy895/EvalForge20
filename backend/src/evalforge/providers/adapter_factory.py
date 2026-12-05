"""Centralized model provider adapter resolution and request preparation."""

from typing import Any

from src.evalforge.core.errors import ProviderError
from src.evalforge.providers.base import BaseProvider
from src.evalforge.providers.schemas import InferenceRequest

PROVIDER_ALIASES: dict[str, str] = {
    "alibaba": "ollama",
    "alibaba / qwen": "ollama",
    "qwen": "ollama",
    "meta": "ollama",
    "meta / llama": "ollama",
    "ollama (local)": "ollama",
    "ollama (cloud/remote)": "ollama",
    "google": "gemini",
    "google gemini": "gemini",
    "azure_openai": "azure",
    "aws_bedrock": "bedrock",
    "local": "ollama",
    "deterministic mock": "mock",
}

EXPLICIT_PROVIDER_PREFIXES = (
    "ollama:",
    "openai:",
    "anthropic:",
    "gemini:",
    "groq:",
    "mistral:",
    "cohere:",
    "together:",
    "fireworks:",
    "deepseek:",
    "huggingface:",
    "azure:",
    "bedrock:",
)


def normalize_provider_key(provider_name: str) -> str:
    """Normalize display provider names and aliases to canonical registry keys."""
    key = provider_name.strip().lower()
    return PROVIDER_ALIASES.get(key, key)


def resolve_provider_name(
    model_identifier: str,
    provider_name: str | None = None,
) -> str:
    """Determine canonical provider key for a model identifier and optional explicit provider."""
    clean_id = (model_identifier or "").strip().lower()

    if clean_id.startswith(("mock:", "mock-")) or clean_id == "mock":
        return "mock"

    for prefix in EXPLICIT_PROVIDER_PREFIXES:
        if clean_id.startswith(prefix):
            return prefix[:-1]

    if provider_name and provider_name.strip():
        return normalize_provider_key(provider_name)

    if clean_id.startswith(("gpt-", "o1-", "o3-")):
        return "openai"
    if clean_id.startswith("claude-"):
        return "anthropic"
    if clean_id.startswith("gemini-"):
        return "gemini"
    if any(tok in clean_id for tok in ("qwen", "llama", "mistral", "deepseek", "phi", "gemma", "nomic")):
        return "ollama"

    return "ollama"


class ModelAdapterRouter:
    """Coordinates centralized provider lookup and standardized inference request construction."""

    def __init__(self, registry: Any) -> None:
        self.registry = registry

    def resolve(
        self,
        model_identifier: str,
        provider_name: str | None = None,
    ) -> BaseProvider:
        target_key = resolve_provider_name(model_identifier, provider_name=provider_name)
        try:
            return self.registry.get(target_key)
        except ProviderError:
            # Fallback to model-inferred provider when an unmapped display label was passed
            inferred_key = resolve_provider_name(model_identifier, provider_name=None)
            return self.registry.get(inferred_key)

    @staticmethod
    def build_inference_request(
        model_identifier: str,
        prompt: str,
        *,
        temperature: float = 0.0,
        max_tokens: int | None = None,
        top_p: float | None = None,
        seed: int | None = None,
        context_length: int | None = None,
        system_prompt: str | None = None,
        stop: list[str] | None = None,
        json_schema: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> InferenceRequest:
        return InferenceRequest(
            model=model_identifier,
            prompt=prompt,
            temperature=temperature,
            max_tokens=max_tokens,
            top_p=top_p,
            seed=seed,
            context_length=context_length,
            system_prompt=system_prompt,
            stop=stop,
            json_schema=json_schema,
            timeout=timeout,
        )
