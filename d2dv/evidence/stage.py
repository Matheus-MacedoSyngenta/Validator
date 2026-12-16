"""Combine the audited final report, local evidence checks and independent opinions."""
import asyncio
import logging
import re
from collections import defaultdict
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ValidationError

from d2dv.ai.stage import AIArtifact, AIStage, Verdict
from d2dv.ai.units import selected_units
from d2dv.engine.artifacts import write_json
from d2dv.reading.stage import Reading
from d2dv.rules.checks import FieldProof, Finding
from d2dv.rules.node_bridge import final_report, review_units
from d2dv.rules.stage import RulesArtifact, load_inputs
from .checks import FieldResult, Pages, consistency, decision, reconcile, verify

if TYPE_CHECKING:
    from d2dv.engine.stages import StudyContext

logger = logging.getLogger(__name__)


class Evidence(BaseModel):
    stage: Literal["evidence"] = "evidence"
    status: Literal["done", "partial"] = "done"
    scope: str
    input_hash: str
    decision: str
    fields: list[FieldResult]
    audited: dict[str, Any]


def merge_second(row: FieldResult, verdict: Verdict, proof: FieldProof, pages: Pages) -> None:
    other = verify(row.model_copy(), verdict, proof, pages)
    row.second_opinion = verdict
    row.explanation = f"First opinion: {row.explanation} Second opinion: {verdict.explanation}"
    if other.outcome == "defect":
        row.resolve("defect", "two_models", "Both models found a defect with verified PDF evidence.")
    else:
        row.resolve("review", "none", "The independent opinion did not confirm the defect. " + other.decision_basis)


async def second_opinions(ctx: "StudyContext", rows: list[FieldResult], ai: AIArtifact, reading: Reading,
                          rules: RulesArtifact, units: list[dict], schema: str, pages: Pages) -> bool:
    candidates = {r.field_path: r for r in rows if r.critical and r.outcome == "defect"
                  and r.proof_type == "ai_quote_verified"}
    model = ctx.settings.models.second_opinion
    if not model:
        try:
            (ctx.batch / "second_opinion_warning.logged").touch(exist_ok=False)
        except FileExistsError:
            pass
        else:
            logger.warning("batch=%s second_opinion=unconfigured", ctx.batch.name)
        for row in candidates.values():
            row.resolve("defect", "one_model", "One model found a defect with verified PDF evidence.")
        return True
    if not candidates:
        return True
    checker = AIStage()
    checker.prepare([])
    opinion = AIArtifact(scope=ctx.code, input_hash=ctx.input_hash, model=model, prompt_version=checker.prompt_version,
                         full_check=False, selection={}, units=[], preliminary_verdicts={})
    original_units = selected_units(units, ai.selection, rules.field_proofs, [p.text for p in reading.pages], schema)
    for unit in original_units:
        requested = [f for f in unit["inventory"] if f["field_path"] in candidates]
        if requested:
            await checker.check_unit(ctx, {**unit, "inventory": requested}, opinion,
                                     ctx.batch.parent / "_cache/second_opinion" / reading.pdf_sha256)
    for path, row in candidates.items():
        merge_second(row, opinion.preliminary_verdicts[path], rules.field_proofs[path], pages)
    return opinion.status == "done"


class EvidenceStage:
    name = "evidence"
    version = "evidence-3"

    def reusable(self, path: Path) -> bool:
        try:
            return Evidence.model_validate_json(path.read_bytes()).status == "done"
        except (FileNotFoundError, ValidationError):
            return False

    async def run(self, ctx: "StudyContext") -> Path:
        ai = AIArtifact.model_validate_json(ctx.artifact.with_name("ai_check.json").read_bytes())
        rules = RulesArtifact.model_validate_json(ctx.artifact.with_name("rules.json").read_bytes())
        reading = Reading.model_validate_json(ctx.artifact.with_name("read_pdf.json").read_bytes())
        inputs, names = await asyncio.to_thread(load_inputs, ctx)
        schema = names["d2d_schema_text"]
        stage1 = dict(report=rules.audited_report, pages=inputs["text"], d2d=inputs["d2d"],
                      ocr_pages=reading.ocr_pages, uncertain_pages=reading.uncertain_pages, d2d_schema_text=schema,
                      stage1_findings=rules.audited_report.get("findings", []))
        units = await review_units(stage1)
        answers = [{"output": {"field_verdicts": [ai.preliminary_verdicts[f["field_path"]].model_dump()
                   for f in u["inventory"] if f["checked_by"] == "ai" and f["field_path"] in ai.preliminary_verdicts]}}
                   for u in units]
        audit = await final_report(stage1, units, answers)
        audit["files"] = {"pdf": names["pdf_file_name"], "d2d_json": names["json_file_name"],
                          "d2d_schema": names["d2d_schema_file"], **(audit.get("files") or {})}
        details = {r["field_path"]: r for r in audit["field_by_field"]}
        for section in ("confirmed_defects", "confirmed_correct_fields", "human_review_queue", "not_applicable_fields"):
            for r in audit[section]:
                details[r["field_path"]].update(r)

        findings: dict[str, list[Finding]] = defaultdict(list)
        aliases = units[0].get("run_info", {}).get("aliases", {}) if units else {}
        for f in rules.stage1_findings:
            path = f.field_path
            if path not in rules.field_proofs:
                for numeric, canonical in sorted(aliases.items(), key=lambda pair: -len(pair[0])):
                    if path.startswith((numeric + ".", numeric + "[")):
                        path = canonical + path[len(numeric):]
                        break
            findings[path].append(f)

        pages = Pages(inputs["text"], reading.ocr_pages, reading.uncertain_pages, ctx.settings.decision.ocr_quote_match_pct)
        rows = []
        for path, proof in rules.field_proofs.items():
            legacy = details.get(path, {})
            first = ai.preliminary_verdicts.get(path)
            row = FieldResult(field_path=path, record_family=re.split(r"[.\[]", path)[0] or "(document level)",
                              critical="critical" in ai.selection[path], d2d_value=legacy.get("d2d_value"),
                              first_opinion=first, checked_by="ai" if first else "rule")
            rows.append(reconcile(row, proof, findings[path], legacy, pages))
        consistency(rows, rules.field_proofs)
        complete = await second_opinions(ctx, rows, ai, reading, rules, units, schema, pages)
        missing = any(f.validation_status == "required_block_missing" for f in rules.stage1_findings)
        result = decision(rows, missing, ctx.settings.decision.max_noncritical_issue_pct)
        return write_json(ctx.artifact, Evidence(scope=ctx.code, input_hash=ctx.input_hash, fields=rows,
                          decision=result, status="done" if complete else "partial", audited=audit))
