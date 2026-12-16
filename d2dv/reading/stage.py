"""Read each page and submit only questionable pages to the configured OCR model."""

import asyncio
import json
from collections import Counter
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Literal

import pymupdf
from pydantic import BaseModel, ValidationError

from d2dv.engine.artifacts import write_json
from d2dv.ingest.batch import pairing_root, sha256
from .ocr import OCRReader, OCRUsage, instructions
from .pages import Page, extract

if TYPE_CHECKING:
    from d2dv.engine.stages import StudyContext


class PageSlots:
    """Reserve space for a complete request without partially holding a group."""

    def __init__(self, limit: int) -> None:
        self.available = limit
        self.condition = asyncio.Condition()

    @asynccontextmanager
    async def reserve(self, count: int) -> AsyncIterator[None]:
        async with self.condition:
            await self.condition.wait_for(lambda: self.available >= count)
            self.available -= count
        try:
            yield
        finally:
            async with self.condition:
                self.available += count
                self.condition.notify_all()


class Reading(BaseModel):
    scope: str
    stage: Literal["read_pdf"] = "read_pdf"
    status: Literal["done", "partial"]
    input_hash: str
    pdf_sha256: str
    ocr_model: str
    ocr_prompt_version: str
    pages: list[Page]
    page_count: int
    trigger_counts: dict[str, int]
    scanned_pages: list[int]
    ocr_pages: list[int]
    uncertain_pages: list[int]
    cache_hits: int
    usage: OCRUsage


class ReadPDF:
    name = "read_pdf"

    @property
    def version(self) -> str:
        return "reading-1-" + instructions()[0]

    def reusable(self, path: Path) -> bool:
        try:
            report = Reading.model_validate_json(path.read_bytes())
            return report.status == "done" and path.with_name("pages.json").is_file()
        except (FileNotFoundError, ValidationError):
            return False

    async def run(self, ctx: "StudyContext") -> Path:
        pdf = ctx.batch / "input" / f"{ctx.code}.pdf"
        output = pairing_root(ctx.batch) / "input" / f"OPT{ctx.code[3:]}.json"
        pdf_hash = sha256(pdf)
        with pymupdf.open(pdf) as doc:
            pages = extract(doc, json.loads(output.read_bytes()), ctx.settings.ocr)
            reader = OCRReader(doc, ctx.gateway, ctx.batch.parent / "_cache/ocr", pdf_hash,
                               ctx.settings.models.ocr, ctx.settings.ocr.dpi)
            pending = []
            for page in pages:
                if not page.triggers:
                    continue
                text = reader.cached(page)
                if text:
                    reader.merge(page, text, cache=False)
                else:
                    pending.append(page)
            group_size = min(ctx.settings.parallel.ocr_pages, ctx.settings.ocr.pages_per_call)
            for start in range(0, len(pending), group_size):
                group = pending[start:start + group_size]
                async with ctx.ocr_slots.reserve(len(group)):
                    await reader.read_group(group)
        missing = [p.n for p in pages if p.uncertain]
        result = Reading(scope=ctx.code, status="partial" if missing else "done", input_hash=ctx.input_hash,
                         pdf_sha256=pdf_hash, ocr_model=reader.model, ocr_prompt_version=reader.version,
                         pages=pages, page_count=len(pages), trigger_counts=dict(Counter(t for p in pages for t in p.triggers)),
                         scanned_pages=[p.n for p in pages if "scanned" in p.triggers],
                         ocr_pages=[p.n for p in pages if p.source != "text"], uncertain_pages=missing,
                         cache_hits=reader.cache_hits, usage=reader.usage)
        write_json(ctx.artifact.with_name("pages.json"), result)
        return write_json(ctx.artifact, result)
