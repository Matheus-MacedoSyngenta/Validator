"""OCR image requests, transcription parsing and per-page cache."""

import base64
import hashlib
import json
import re
import sysconfig
from decimal import Decimal
from pathlib import Path
from typing import Any
from collections.abc import Callable

import pymupdf
from pydantic import BaseModel, ValidationError

from d2dv.engine.artifacts import write_json
from d2dv.portkey.client import PortkeyClient, PortkeyError
from .pages import Page, render

MARK = "[PAGE READ BY OCR - text read from the page image, small character errors are possible]\n"
HEADER = re.compile(r"^[ \t]*=+[ \t]*PAGE[ \t]+(\d+)[ \t]*=+[ \t]*\r?$", re.I | re.M)


def instructions() -> tuple[str, str]:
    filename = Path("prompts/ocr_instructions.md")
    path = Path(__file__).resolve().parents[2] / filename
    if not path.is_file():
        path = Path(sysconfig.get_path("data")) / "share/d2dv" / filename
    header, text = path.read_text(encoding="utf-8").split("\n", 1)
    version = header.removeprefix("# ").strip() + "-" + hashlib.sha256(text.encode()).hexdigest()[:12]
    return version, text.strip()


def transcriptions(content: str, asked: list[int], cut: bool) -> dict[int, str]:
    content = re.sub(r"^\s*```[a-z]*\s*|\s*```\s*$", "", content, flags=re.I).strip()
    parts = HEADER.split(content)
    entries: list[tuple[int, str]] = []
    if len(parts) >= 3:
        entries = [(int(parts[i]), parts[i+1]) for i in range(1, len(parts), 2)]
        if cut:
            entries.pop()
    elif not cut:
        try:
            answer = json.loads(content)
        except ValueError:
            answer = None
        if isinstance(answer, dict) and isinstance(answer.get("pages"), list):
            rows = answer["pages"]
            for i, row in enumerate(rows):
                if not isinstance(row, dict):
                    continue
                number = row.get("page", asked[i] if len(rows) == len(asked) else None)
                if str(number).isdigit():
                    entries.append((int(number), row.get("text") or row.get("markdown")))
        elif len(asked) == 1 and not content.startswith(("{", "[{", "===")):
            entries = [(asked[0], content)]
    result = {}
    for n, text in entries:
        if n not in asked or n in result or not isinstance(text, str):
            continue
        clean = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", text).strip()
        if re.sub(r"\[illegible\]|\s+", "", clean, flags=re.I):
            result[n] = clean
    return result


class OCRUsage(BaseModel):
    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: Decimal = Decimal(0)
    unpriced_calls: int = 0


class CachedPage(BaseModel):
    page: int
    text: str
    dpi: int = 200


class OCRReader:
    def __init__(self, doc: pymupdf.Document, gateway: Callable[[], PortkeyClient], cache_root: Path,
                 pdf_hash: str, model: str, dpi: int) -> None:
        self.doc = doc
        self.gateway = gateway
        self.version, self.prompt = instructions()
        key = hashlib.sha256(json.dumps([model, self.version]).encode()).hexdigest()
        self.cache = cache_root / pdf_hash / key
        self.model = model
        self.dpi = dpi
        self.usage = OCRUsage()
        self.cache_hits = 0

    def cached(self, page: Page) -> str | None:
        path = self.cache / f"{page.n}.json"
        try:
            entry = CachedPage.model_validate_json(path.read_bytes())
        except (FileNotFoundError, ValidationError):
            return None
        if entry.page == page.n and entry.dpi == self.dpi and entry.text.strip():
            self.cache_hits += 1
            return entry.text
        return None

    async def request(self, pages: list[Page]) -> tuple[dict[int, str], str]:
        content: list[dict[str, Any]] = []
        numbers = [p.n for p in pages]
        for page in pages:
            try:
                png = render(self.doc, page, self.dpi)
            except (RuntimeError, ValueError, pymupdf.mupdf.FzErrorBase):
                return {}, "render_failed"
            content.append({"type": "text", "text": f"PDF page {page.n} of {len(self.doc)}"})
            content.append({"type": "image_url", "image_url": {
                "url": "data:image/png;base64," + base64.b64encode(png).decode("ascii")}})
        messages = [{"role": "system", "content": self.prompt}, {"role": "user", "content": content}]
        try:
            client = self.gateway()
            self.usage.calls += 1
            reply = await client.chat(self.model, messages, max_tokens=24000)
        except PortkeyError as error:
            return {}, str(error)
        self.usage.prompt_tokens += reply.usage.prompt_tokens
        self.usage.completion_tokens += reply.usage.completion_tokens
        self.usage.cost_usd += reply.cost or 0
        self.usage.unpriced_calls += int(reply.cost is None)
        if reply.finish_reason not in {"stop", "length"}:
            return {}, "incomplete_response"
        return transcriptions(reply.text, numbers, reply.finish_reason == "length"), "missing_or_truncated"

    def merge(self, page: Page, text: str, *, cache: bool) -> None:
        if cache:
            write_json(self.cache / f"{page.n}.json", CachedPage(page=page.n, text=text, dpi=self.dpi))
        if {"scanned", "unreadable_text"}.intersection(page.triggers):
            page.text, page.source = MARK + text, "ocr"
        else:
            page.text, page.source = page.text.rstrip() + "\n\n" + MARK + text, "both"
        page.uncertain = False
        page.ocr_error = None

    async def read_group(self, pages: list[Page]) -> None:
        found, reason = await self.request(pages)
        for page in pages:
            error = reason
            text = found.get(page.n)
            if not text and (reason == "missing_or_truncated" or reason == "render_failed" and len(pages) > 1):
                single, error = await self.request([page])
                text = single.get(page.n)
            if text:
                self.merge(page, text, cache=True)
            else:
                page.uncertain, page.ocr_error = True, error
