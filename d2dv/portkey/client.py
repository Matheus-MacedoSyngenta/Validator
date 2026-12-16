"""Async chat client for the configured company gateway."""

import asyncio
import logging
import os
import random
import time
from collections.abc import Callable, Mapping, Sequence
from decimal import Decimal
from pathlib import Path
from types import TracebackType
from typing import Any, Self

import httpx
from dotenv import dotenv_values
from pydantic import BaseModel, Field, NonNegativeInt, SecretStr, TypeAdapter, ValidationError

from d2dv.config.settings import ModelSlug, Settings
from d2dv.portkey.limiter import ConcurrencyLimiter

logger = logging.getLogger(__name__)
MAX_ATTEMPTS = 6
MODEL = TypeAdapter(ModelSlug)


class PortkeyError(Exception):
    """Safe to display. Gateway request and response bodies are excluded."""


class MissingKeyError(PortkeyError):
    pass


class GatewayBoundaryError(PortkeyError):
    pass


class RetryExhaustedError(PortkeyError):
    pass


class Usage(BaseModel):
    prompt_tokens: NonNegativeInt
    completion_tokens: NonNegativeInt


class ChatResult(BaseModel):
    text: str
    finish_reason: str
    usage: Usage
    cost: Decimal | None = Field(default=None, ge=0, allow_inf_nan=False)


def read_api_key() -> SecretStr:
    key = os.environ.get("PORTKEY_API_KEY") or dotenv_values(Path(".env")).get("PORTKEY_API_KEY")
    if not key or not key.strip():
        raise MissingKeyError("Set PORTKEY_API_KEY in the environment or the local .env file.")
    return SecretStr(key.strip())


def parse_result(response: httpx.Response) -> ChatResult:
    try:
        body = response.json()
        choice = body["choices"][0]
        usage = body["usage"]
        return ChatResult(
            text=choice["message"]["content"],
            finish_reason=choice["finish_reason"],
            usage=usage,
            cost=usage.get("cost", body.get("cost")),
        )
    except (ValueError, TypeError, IndexError, KeyError, AttributeError):
        pass
    raise PortkeyError("Invalid chat completion returned by the gateway.")


def gateway_error(response: httpx.Response) -> PortkeyError:
    # Only known API identifiers are safe to display. Free text can contain study data.
    try:
        body = response.json()
    except ValueError:
        body = None
    details = body.get("error") if isinstance(body, dict) else None
    labels = []
    if isinstance(details, dict):
        for name, allowed in (
            ("code", ("unsupported_parameter", "unsupported_value", "invalid_value",
                      "model_not_found", "DeploymentNotFound", "invalid_request_error")),
            ("param", ("model", "max_tokens", "max_completion_tokens", "temperature",
                       "messages", "response_format")),
        ):
            if details.get(name) in allowed:
                labels.append(f"{name}={details[name]}")
    suffix = f" ({', '.join(labels)})" if labels else ""
    return PortkeyError(f"Gateway returned HTTP {response.status_code}{suffix}.")


class PortkeyClient:
    def __init__(self, settings: Settings, *, limiter: ConcurrencyLimiter | None = None,
                 before_attempt: Callable[[], None] | None = None,
                 on_attempt: Callable[[str, ChatResult | None], None] | None = None) -> None:
        self._before_attempt = before_attempt
        self._on_attempt = on_attempt
        self._key = read_api_key()
        self._endpoint = httpx.URL(str(settings.portkey.base_url).rstrip("/") + "/chat/completions")
        self.limiter = limiter or ConcurrencyLimiter(settings.parallel.ai_calls_per_study)
        self._http = httpx.AsyncClient(
            follow_redirects=False,
            timeout=httpx.Timeout(120, connect=15),
            event_hooks={"request": [self._authorize]},
        )

    async def _authorize(self, request: httpx.Request) -> None:
        if request.url != self._endpoint or request.method != "POST":
            raise GatewayBoundaryError("Refused a request outside the configured chat endpoint.")
        request.headers["x-portkey-api-key"] = self._key.get_secret_value()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._http.aclose()

    async def chat(
        self, model: str, messages: Sequence[Mapping[str, Any]], *, max_tokens: int,
        temperature: float | None = None, response_format: Mapping[str, Any] | None = None,
    ) -> ChatResult:
        try:
            MODEL.validate_python(model)
        except ValidationError:
            raise PortkeyError("Use a configured @provider/model slug.") from None
        token_parameter = "max_completion_tokens" if model.partition("/")[2] == "gpt-6.2-sol" else "max_tokens"
        payload: dict[str, Any] = {"model": model, "messages": list(messages), token_parameter: max_tokens}
        if temperature is not None:
            payload["temperature"] = temperature
        if response_format is not None:
            payload["response_format"] = response_format

        for attempt in range(1, MAX_ATTEMPTS + 1):
            async with self.limiter:
                if self._before_attempt:
                    self._before_attempt()
                started = time.monotonic()
                try:
                    response = await self._http.post(self._endpoint, json=payload)
                except httpx.TimeoutException:
                    status = "timeout"
                except httpx.RequestError:
                    raise PortkeyError("Gateway connection failed.") from None
                else:
                    status = str(response.status_code)
                    if response.is_success:
                        result = parse_result(response)
                        logger.info(
                            "model=%s latency_ms=%.0f status=%s prompt_tokens=%d completion_tokens=%d",
                            model, (time.monotonic() - started) * 1000, status,
                            result.usage.prompt_tokens, result.usage.completion_tokens,
                        )
                        if self._on_attempt:
                            self._on_attempt(status, result)
                        return result
                    if response.status_code != 429 and not response.is_server_error:
                        logger.warning(
                            "model=%s latency_ms=%.0f status=%s attempt=%d",
                            model, (time.monotonic() - started) * 1000, status, attempt,
                        )
                        if response.is_redirect:
                            raise GatewayBoundaryError("Gateway redirects are disabled.")
                        raise gateway_error(response)
                if self._on_attempt:
                    self._on_attempt(status, None)
            logger.warning(
                "model=%s latency_ms=%.0f status=%s attempt=%d",
                model, (time.monotonic() - started) * 1000, status, attempt,
            )
            if attempt < MAX_ATTEMPTS:
                await asyncio.sleep(random.uniform(0.5, 1.0) * 2 ** (attempt - 1))
        raise RetryExhaustedError(f"Gateway failed after {MAX_ATTEMPTS} attempts ({status}).")
