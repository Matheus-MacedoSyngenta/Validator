"""Obtain preliminary field verdicts from the configured validator through Portkey."""
import asyncio
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from d2dv.engine.artifacts import write_json
from d2dv.portkey.client import ChatResult
from d2dv.reading.ocr import OCRUsage
from d2dv.reading.stage import Reading
from d2dv.rules.node_bridge import review_units
from d2dv.rules.stage import RulesArtifact, load_inputs
from .selection import critical_paths, digest, resource, select
from .units import Unit, messages, selected_units

if TYPE_CHECKING:
    from d2dv.engine.stages import StudyContext


class Verdict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    field: str
    status: Literal["correct", "missing_extraction", "incorrect_value", "incomplete_extraction",
                    "wrong_mapping", "unsupported_value", "evidence_mismatch", "conflicting_pdf_evidence",
                    "unverifiable", "not_applicable"]
    pdf_quote: str = Field(max_length=200)
    pdf_page: int | None
    pdf_value: str | None
    explanation: str = Field(min_length=1)


class Response(BaseModel):
    model_config = ConfigDict(extra="forbid")
    field_verdicts: list[Verdict]


class AIArtifact(BaseModel):
    scope: str
    stage: Literal["ai_check"] = "ai_check"
    status: Literal["done", "partial"] = "done"
    input_hash: str
    model: str
    prompt_version: str
    full_check: bool
    selection: dict[str, list[str]]
    units: list[list[str]]
    preliminary_verdicts: dict[str, Verdict]
    cache_hits: int = 0
    usage: OCRUsage = Field(default_factory=OCRUsage)


def parse_verdicts(reply: ChatResult, inventory: list[Unit], pages: list[int]) -> list[Verdict]:
    if reply.finish_reason != "stop":
        raise ValueError("Incomplete completion")
    rows = Response.model_validate_json(reply.text).field_verdicts
    by_name = {v.field: v for v in rows}
    expected = {f["field"] for f in inventory}
    if len(rows) != len(inventory) or expected != by_name.keys():
        raise ValueError("Incorrect field coverage")
    if any((v.pdf_page is not None and v.pdf_page not in pages) or (v.pdf_quote and v.pdf_page is None)
           for v in rows):
        raise ValueError("Unexpected page")
    return [by_name[f["field"]] for f in inventory]


class AIStage:
    name = "ai_check"

    def __init__(self) -> None:
        # Resources are loaded once per batch, after acquiring the runner lock.
        self.sampled: set[str] = set()

    def prepare(self, sampled: list[str]) -> None:
        self.sampled = set(sampled)
        self.critical = critical_paths()
        prompts = [resource(f"prompts/validator_{kind}.md").read_text(encoding="utf-8")
                   for kind in ("system", "user")]
        self.prompt_version = "validator-1-" + digest(*prompts)[:16]
        self.system, self.template = [p.split("\n", 1)[1].strip() for p in prompts]
        self.version = digest(self.prompt_version, sorted(self.critical), sampled)

    def reusable(self, path: Path) -> bool:
        try:
            return AIArtifact.model_validate_json(path.read_bytes()).status == "done"
        except (FileNotFoundError, ValidationError):
            return False

    async def run(self, ctx: "StudyContext") -> Path:
        rules = RulesArtifact.model_validate_json(ctx.artifact.with_name("rules.json").read_bytes())
        reading = Reading.model_validate_json(ctx.artifact.with_name("read_pdf.json").read_bytes())
        inputs, normalized = await asyncio.to_thread(load_inputs, ctx)
        pages = inputs["text"]
        schema = normalized["d2d_schema_text"]
        audited = await review_units(dict(pages=pages, d2d=inputs["d2d"], d2d_schema_text=schema))
        selection = select(rules.field_proofs, self.critical, ctx.code in self.sampled)
        units = selected_units(audited, selection, rules.field_proofs, pages, schema)
        artifact = AIArtifact(scope=ctx.code, input_hash=ctx.input_hash, model=ctx.settings.models.validator,
                              prompt_version=self.prompt_version, full_check=ctx.code in self.sampled,
                              selection=selection, units=[[f["field_path"] for f in u["inventory"]] for u in units],
                              preliminary_verdicts={})
        cache = ctx.batch.parent / "_cache/ai" / reading.pdf_sha256
        queue = iter(units)

        stopped = asyncio.Event()

        async def worker() -> None:
            try:
                for unit in queue:
                    if stopped.is_set():
                        return
                    await self.check_unit(ctx, unit, artifact, cache)
            except BaseException:
                stopped.set()
                raise

        workers = min(len(units), ctx.settings.parallel.ai_calls_per_study)
        # Account for replies already in flight before closing this stage's usage record.
        results = await asyncio.gather(*(worker() for _ in range(workers)), return_exceptions=True)
        for result in results:
            if isinstance(result, BaseException):
                raise result
        if artifact.preliminary_verdicts.keys() != {p for p, why in selection.items() if why}:
            raise ValueError("Incomplete review coverage")
        return write_json(ctx.artifact, artifact)

    async def check_unit(self, ctx: "StudyContext", unit: Unit, artifact: AIArtifact, cache: Path) -> None:
        context_key = digest(artifact.prompt_version, artifact.model, unit["owner_path"], unit["record_json"],
                             unit["linked_records_json"], unit["page_context"], unit["instructions_excerpt"])
        pending = []
        files = []
        for field in unit["inventory"]:
            key = digest(context_key, field["field_path"], field["value"], field.get("presence"),
                         field.get("definition"), field.get("allowed"))
            path = cache / key[:2] / (key + ".json")
            try:
                verdict = Verdict.model_validate_json(path.read_bytes())
                if verdict.field != field["field"]:
                    raise ValueError("Wrong cached field")
            except (FileNotFoundError, ValueError):
                files.append(path)
                pending.append(field)
            else:
                artifact.cache_hits += 1
                artifact.preliminary_verdicts[field["field_path"]] = verdict
        if not pending:
            return

        payload = messages(self.system, self.template, unit, pending)
        schema = {"type": "json_schema", "json_schema": {"name": "field_review", "strict": True,
                                                         "schema": Response.model_json_schema()}}
        usage = artifact.usage
        for attempt in range(2):
            usage.calls += 1
            reply = await ctx.gateway().chat(artifact.model, payload, max_tokens=16384,
                                             temperature=None if artifact.model.endswith("/gpt-6.2-sol") else 0,
                                             response_format=schema)
            usage.prompt_tokens += reply.usage.prompt_tokens
            usage.completion_tokens += reply.usage.completion_tokens
            if reply.cost is None:
                usage.unpriced_calls += 1
            else:
                usage.cost_usd += reply.cost
            try:
                verdicts = parse_verdicts(reply, pending, unit["pages_provided"])
            except ValueError:
                if attempt == 0:
                    payload.append({"role": "assistant", "content": reply.text})
                    payload.append({"role": "user", "content": "Repair the response. Return valid schema JSON, "
                                    "one verdict per listed field with its exact name and a supplied page or null."})
                    continue
                artifact.status = "partial"
                verdicts = [Verdict(field=f["field"], status="unverifiable", pdf_quote="", pdf_page=None,
                                    pdf_value=None, explanation="The validator returned two invalid responses.")
                            for f in pending]
            else:
                for path, verdict in zip(files, verdicts, strict=True):
                    write_json(path, verdict)
            for field, verdict in zip(pending, verdicts, strict=True):
                artifact.preliminary_verdicts[field["field_path"]] = verdict
            break
