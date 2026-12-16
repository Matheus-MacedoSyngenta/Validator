"""Offline checks for Phase 0. All HTTP calls use a mock gateway."""

import asyncio
import json
import logging
import secrets
import subprocess
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest
import respx
from pydantic import ValidationError

from d2dv.cli import doctor
from d2dv.config.settings import Settings, load_settings
from d2dv.portkey.client import GatewayBoundaryError, MissingKeyError, PortkeyClient, PortkeyError, RetryExhaustedError
from d2dv.portkey.limiter import ConcurrencyLimiter

CONFIG = Path(__file__).resolve().parents[1] / "config/settings.yaml"
MESSAGES = [{"role": "user", "content": "synthetic input for log capture"}]


@pytest.fixture
def settings() -> Settings:
    return load_settings(CONFIG)


@pytest.fixture(autouse=True)
def dummy_key(monkeypatch: pytest.MonkeyPatch) -> str:
    value = secrets.token_hex(16)
    monkeypatch.setenv("PORTKEY_API_KEY", value)
    return value


def endpoint(settings: Settings) -> str:
    return str(settings.portkey.base_url).rstrip("/") + "/chat/completions"


def completion() -> httpx.Response:
    return httpx.Response(200, json={
        "choices": [{"message": {"content": "OK"}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 3, "completion_tokens": 1, "cost": "0.0002"},
    })


async def test_retry_then_success(
    settings: Settings, dummy_key: str, caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch, respx_mock: respx.MockRouter,
) -> None:
    caplog.set_level(logging.DEBUG)
    sleep = AsyncMock()
    monkeypatch.setattr("d2dv.portkey.client.asyncio.sleep", sleep)
    route = respx_mock.post(endpoint(settings)).mock(side_effect=[
        httpx.Response(429, text=MESSAGES[0]["content"]), completion(),
    ])
    async with PortkeyClient(settings) as client:
        result = await client.chat(settings.models.validator, MESSAGES, max_tokens=16,
                                   temperature=0, response_format={"type": "json_object"})
    assert route.call_count == 2
    sleep.assert_awaited_once()
    request = route.calls.last.request
    assert request.headers["x-portkey-api-key"] == dummy_key
    assert json.loads(request.content)["temperature"] == 0
    assert json.loads(request.content)["response_format"] == {"type": "json_object"}
    assert (result.text, result.finish_reason, result.cost) == ("OK", "stop", Decimal("0.0002"))
    assert (result.usage.prompt_tokens, result.usage.completion_tokens) == (3, 1)
    assert "status=429" in caplog.text and "prompt_tokens=3" in caplog.text
    assert dummy_key not in caplog.text
    assert MESSAGES[0]["content"] not in caplog.text


@pytest.mark.parametrize("failure", ["timeout", "503"])
async def test_retry_limit(
    failure: str, settings: Settings, monkeypatch: pytest.MonkeyPatch, respx_mock: respx.MockRouter,
) -> None:
    sleep = AsyncMock()
    monkeypatch.setattr("d2dv.portkey.client.asyncio.sleep", sleep)
    route = respx_mock.post(endpoint(settings))
    if failure == "timeout":
        route.mock(side_effect=httpx.ReadTimeout("simulated timeout"))
    else:
        route.respond(503)
    async with PortkeyClient(settings) as client:
        with pytest.raises(RetryExhaustedError, match="6 attempts"):
            await client.chat(settings.models.validator, MESSAGES, max_tokens=16)
    assert route.call_count == 6 and sleep.await_count == 5


async def test_foreign_url_rejected_before_transport(settings: Settings, respx_mock: respx.MockRouter) -> None:
    async with PortkeyClient(settings) as client:
        with pytest.raises(GatewayBoundaryError):
            await client._http.post("https://other.invalid/v1/chat/completions", json={})
    assert not respx_mock.calls


async def test_redirect_refused(settings: Settings, respx_mock: respx.MockRouter) -> None:
    respx_mock.post(endpoint(settings)).respond(307, headers={"Location": "https://other.invalid/"})
    async with PortkeyClient(settings) as client:
        with pytest.raises(GatewayBoundaryError):
            await client.chat(settings.models.validator, MESSAGES, max_tokens=16)
    assert len(respx_mock.calls) == 1


async def test_key_required_and_local_dotenv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, settings: Settings,
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PORTKEY_API_KEY")
    with pytest.raises(MissingKeyError, match="PORTKEY_API_KEY"):
        PortkeyClient(settings)
    (tmp_path / ".env").write_text("PORTKEY_API_KEY=" + secrets.token_hex(16), encoding="utf-8")
    async with PortkeyClient(settings):
        pass


async def test_resize_inflight() -> None:
    limiter = ConcurrencyLimiter(2)

    async def enter_once() -> None:
        async with limiter:
            pass

    async with limiter:
        async with limiter:
            limiter.resize(1)
            waiting = asyncio.create_task(enter_once())
            await asyncio.sleep(0)
            assert not waiting.done()
        await asyncio.sleep(0)
        assert not waiting.done()
        limiter.resize(2)
        await asyncio.wait_for(waiting, timeout=1)


async def test_doctor(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, respx_mock: respx.MockRouter,
    dummy_key: str, capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: subprocess.CompletedProcess([], 0, "v20.0.0"))
    route = respx_mock.post(endpoint(settings)).mock(return_value=completion())
    assert await doctor(CONFIG) == 0
    output = capsys.readouterr().out
    assert dummy_key not in output
    assert "prompt_tokens=3 completion_tokens=1" in output
    assert json.loads(route.calls.last.request.content)["messages"][0]["content"] == "Reply with OK"


def test_invalid_config(settings: Settings) -> None:
    data = settings.model_dump()
    data["sample"]["full_check_pct"] = 101
    with pytest.raises(ValidationError):
        Settings.model_validate(data)


@pytest.mark.parametrize(("slug", "limit_name"), [
    ("@test/gpt-6.2-sol", "max_completion_tokens"),
    ("@test/gemini-3.5-flash", "max_tokens"),
])
async def test_token_limit_and_safe_error(
    slug: str, limit_name: str, settings: Settings, respx_mock: respx.MockRouter,
) -> None:
    route = respx_mock.post(endpoint(settings)).respond(400, json={"error": {
        "message": MESSAGES[0]["content"], "code": "unsupported_parameter", "param": limit_name,
    }})
    async with PortkeyClient(settings) as client:
        with pytest.raises(PortkeyError) as caught:
            await client.chat(slug, MESSAGES, max_tokens=128)
    assert str(caught.value) == f"Gateway returned HTTP 400 (code=unsupported_parameter, param={limit_name})."
    assert route.call_count == 1
    assert json.loads(route.calls.last.request.content) == {"model": slug, "messages": MESSAGES, limit_name: 128}
