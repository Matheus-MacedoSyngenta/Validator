"""Combine the audited stage-one report with per-field rules and proof strength."""

import asyncio
import csv
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel

from d2dv.engine.artifacts import write_json
from d2dv.ingest.batch import BatchRecord, pairing_root
from d2dv.reading.stage import Reading
from .checks import Checks, FieldProof, Finding
from .node_bridge import run_audited

if TYPE_CHECKING:
    from d2dv.engine.stages import StudyContext


class RulesArtifact(BaseModel):
    stage: Literal["rules"] = "rules"
    status: Literal["done"] = "done"
    scope: str
    input_hash: str
    audited_report: dict[str, Any]
    stage1_findings: list[Finding]
    field_proofs: dict[str, FieldProof]
    proof_counts: dict[str, int]
    schema_kind: str


def load_inputs(ctx: "StudyContext") -> tuple[dict[str, Any], dict[str, Any]]:
    reading = Reading.model_validate_json(ctx.artifact.with_name("read_pdf.json").read_bytes())
    batch = BatchRecord.model_validate_json((ctx.batch / "batch.json").read_bytes())
    pairs = pairing_root(ctx.batch)
    with (pairs / "manifest.csv").open(encoding="utf-8-sig", newline="") as stream:
        row = next(row for row in csv.DictReader(stream) if row["code"] == ctx.code and row["kind"] == "pair")
    output = pairs / "input" / f"OPT{ctx.code[3:]}.json"
    schema = (ctx.batch / batch.schema_copy).read_bytes().decode("utf-8-sig")
    triggers = {p.n: p.triggers[0] for p in reading.pages if p.triggers}
    ocr_status = "not needed" if not triggers else "done"
    if reading.uncertain_pages:
        ocr_status = "partial" if reading.ocr_pages else "failed"
    return ({
        "text": [p.text for p in reading.pages], "d2d": json.loads(output.read_bytes()),
        "scanned_pages": reading.scanned_pages, "ocr_pages": reading.ocr_pages,
        "uncertain_pages": reading.uncertain_pages, "pages_to_read": list(triggers),
        "read_reasons": triggers, "ocr_status": ocr_status,
    }, {
        "pdf_file_name": row["original_pdf_name"], "json_file_name": row["original_output_name"],
        "d2d_schema_file": batch.schema_name, "d2d_schema_text": schema, "run_ai_confirmation": "Yes",
    })


def build_artifact(ctx: "StudyContext", audited: dict[str, Any]) -> Path:
    legacy = audited["stage1"]
    checks = Checks(legacy["pages"], legacy["uncertain_pages"], legacy["d2d_schema_text"])
    checks.evaluate(legacy, audited["field_findings"])
    result = RulesArtifact(scope=ctx.code, input_hash=ctx.input_hash, audited_report=legacy["report"],
                           stage1_findings=checks.findings, field_proofs=checks.fields,
                           proof_counts=checks.counts(), schema_kind=checks.template.kind)
    return write_json(ctx.artifact, result)


class RulesStage:
    name = "rules"
    version = "rules-2"

    async def run(self, ctx: "StudyContext") -> Path:
        reading, normalized = await asyncio.to_thread(load_inputs, ctx)
        audited = await run_audited(reading, normalized, inventory=True)
        return await asyncio.to_thread(build_artifact, ctx, audited)
