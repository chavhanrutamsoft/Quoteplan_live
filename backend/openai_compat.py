"""Chat Completions kwargs compatible with GPT-4.x and GPT-5.x families."""
from __future__ import annotations

from typing import Any


def _is_reasoning_model(model: str) -> bool:
    """True for models that reject temperature / max_tokens (GPT-5, o-series)."""
    m = (model or "").strip().lower()
    return (
        m.startswith("gpt-5")
        or m.startswith("o1")
        or m.startswith("o3")
        or m.startswith("o4")
    )


def chat_completion_kwargs(
    model: str,
    *,
    max_tokens: int,
    temperature: float | None = 0,
    reasoning_effort: str | None = "low",
) -> dict[str, Any]:
    """Build create() kwargs for Chat Completions across model generations.

    GPT-5 / o-series:
    - use max_completion_tokens (not max_tokens)
    - omit temperature (only default 1 is accepted)
    - optionally set reasoning_effort (low keeps latency/cost closer to GPT-4.1 mini)

    Older models (gpt-4.1-mini, gpt-4o-mini, …): keep max_tokens + temperature.
    """
    kwargs: dict[str, Any] = {"model": model}
    if _is_reasoning_model(model):
        kwargs["max_completion_tokens"] = max_tokens
        if reasoning_effort:
            kwargs["reasoning_effort"] = reasoning_effort
    else:
        kwargs["max_tokens"] = max_tokens
        if temperature is not None:
            kwargs["temperature"] = temperature
    return kwargs
