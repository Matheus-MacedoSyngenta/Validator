"""Run the packaged, audited n8n code locally with UTF-8 JSON over pipes."""

import asyncio
import json
from pathlib import Path
from typing import Any


class BridgeError(RuntimeError):
    """A safe diagnostic that contains no study data."""


async def run_audited(reading: dict[str, Any], normalized: dict[str, Any], *,
                      inventory: bool = False, timeout: float = 120) -> dict[str, Any]:
    return await _invoke({"reading": reading, "normalized": normalized, "inventory": inventory}, timeout)


async def review_units(stage1: dict[str, Any]) -> list[dict[str, Any]]:
    return await _invoke({"units": stage1}, 120)


async def final_report(stage1: dict[str, Any], units: list[dict[str, Any]],
                       answers: list[dict[str, Any]]) -> dict[str, Any]:
    return await _invoke({"final": {"stage1": stage1, "units": units, "answers": answers}}, 120)


async def format_output(text: str, schema: str, name: str) -> dict[str, Any]:
    return await _invoke({"format": {"d2d_text": text, "d2d_schema_text": schema, "json_file_name": name}}, 120)


async def _invoke(request: dict[str, Any], timeout: float) -> Any:
    payload = json.dumps(request, ensure_ascii=True, allow_nan=False).encode()
    try:
        proc = await asyncio.create_subprocess_exec(
            "node", str(Path(__file__).with_name("bridge.js")),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    except OSError:
        raise BridgeError("Unable to start Node.js for audited rule checks.") from None
    try:
        async with asyncio.timeout(timeout):
            output, _ = await proc.communicate(payload)
    except (TimeoutError, asyncio.CancelledError) as error:
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
        await proc.wait()
        if isinstance(error, TimeoutError):
            raise BridgeError("Audited rule checks exceeded their time limit.") from None
        raise
    if proc.returncode:
        raise BridgeError("Audited rule checks failed on the supplied input.")
    try:
        return json.loads(output)
    except ValueError:
        raise BridgeError("Node.js returned an invalid rules artifact.") from None
