"""Publish the viewer-compatible report and the audited, value-preserving D2D output."""
import json
import sqlite3
import time
from collections import Counter, defaultdict
from contextlib import closing
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, RootModel

from d2dv.ai.stage import AIArtifact
from d2dv.engine.artifacts import write_bytes, write_json
from d2dv.evidence.stage import Evidence
from d2dv.ingest.batch import BatchRecord, pairing_root, sha256
from d2dv.reading.stage import Reading
from d2dv.rules.node_bridge import format_output

if TYPE_CHECKING:
    from d2dv.engine.stages import StudyContext


VIEW_RESULTS = {"correct": "confirmed_correct", "defect": "confirmed_defect", "review": "needs_human_review",
                "not_applicable": "not_applicable", "not_extracted": "needs_human_review"}
SECTIONS = {"correct": "confirmed_correct_fields", "defect": "confirmed_defects", "review": "human_review_queue",
            "not_applicable": "not_applicable_fields", "not_extracted": "human_review_queue"}


class Outputs(BaseModel):
    stage: Literal["study_outputs"] = "study_outputs"
    status: Literal["done"] = "done"
    scope: str
    input_hash: str
    report_sha256: str
    organized_sha256: str


def metrics(batch: Path, code: str) -> dict[str, Any]:
    with closing(sqlite3.connect(batch / "engine.sqlite")) as db:
        rows = db.execute("SELECT stage,SUM(COALESCE(duration, ?-started)), SUM(prompt_tokens),"
                          "SUM(completion_tokens), SUM(cost_nusd), SUM(unpriced_calls) "
                          "FROM stage_runs WHERE code=? GROUP BY stage", (time.time(), code)).fetchall()
    return dict(timings_seconds={r[0]: round(r[1], 3) for r in rows}, prompt_tokens=sum(r[2] for r in rows),
                completion_tokens=sum(r[3] for r in rows), cost_usd=str(Decimal(sum(r[4] for r in rows)) / 10**9),
                unpriced_calls=sum(r[5] for r in rows))


def build_report(evidence: Evidence, ai: AIArtifact) -> dict[str, Any]:
    report = evidence.audited.copy()
    report["field_by_field"] = []
    for section in SECTIONS.values():
        report[section] = []
    counts: Counter[str] = Counter()
    groups: dict[str, Counter] = defaultdict(Counter)
    for field in evidence.fields:
        result = VIEW_RESULTS[field.outcome]
        row = field.model_dump()
        row.update(final_result=result, reason=field.decision_basis, basis=field.decision_basis)
        if field.decision_basis != field.explanation:
            row["explanation"] = (field.decision_basis + " " + field.explanation).strip()
        report["field_by_field"].append({k: row[k] for k in ("field_path", "record_family", "d2d_value",
                                        "final_result", "outcome", "severity", "checked_by", "proof_type", "critical")})
        report[SECTIONS[field.outcome]].append(row)
        counts[result] += 1
        group = groups[field.record_family]
        group["fields"] += 1
        group[{"confirmed_correct": "correct", "confirmed_defect": "defects",
               "needs_human_review": "review", "not_applicable": "not_applicable"}[result]] += 1
    total = len(evidence.fields)

    def pct(n: int, denominator: int = total) -> float:
        return round(100 * n / denominator, 1) if denominator else 0

    summary = report["summary"].copy()
    for key in VIEW_RESULTS.values():
        name = "confirmed_defects" if key == "confirmed_defect" else key
        summary[name] = counts[key]
        summary[name + "_pct"] = pct(counts[key])
    summary.update(decision=evidence.decision, fields_with_final_verdict=total, coverage_pct=pct(total),
                   fields_assessed=total, records_sent_to_ai=len(ai.units),
                   checked_by_ai=sum(bool(reasons) for reasons in ai.selection.values()),
                   checked_by_rules=sum(not reasons for reasons in ai.selection.values()),
                   of_which_empty_fields_accepted=sum(f.outcome == "correct" and f.d2d_value in (None, "", [], {})
                                                      for f in evidence.fields),
                   not_extracted=sum(f.outcome == "not_extracted" for f in evidence.fields),
                   correct_pct_of_applicable_fields=pct(counts["confirmed_correct"], total-counts["not_applicable"]),
                   defects_by_type=Counter(r["ai_status"] for r in report["confirmed_defects"]),
                   defects_by_severity=Counter(r["severity"] for r in report["confirmed_defects"]),
                   review_reasons=Counter(r["decision_basis"] for r in report["human_review_queue"]),
                   by_record_family={k: {**{name: g[name] for name in ("fields", "correct", "defects", "review",
                                     "not_applicable")}, "correct_pct": pct(g["correct"], g["fields"])}
                                     for k, g in groups.items()},
                   not_counted="Field assessment includes schema-only leaves.")
    report.update(summary=summary, decision=evidence.decision, ai_check_status=ai.status,
                  evidence_status=evidence.status)
    return report


def output_paths(batch: Path, code: str) -> tuple[Path, Path]:
    return batch / "reports" / f"{code}_report.json", batch / "reports" / f"OPT{code[3:]}_organized.json"


class StudyOutputs:
    name = "study_outputs"
    version = "study-outputs-1"

    def reusable(self, path: Path) -> bool:
        try:
            saved = Outputs.model_validate_json(path.read_bytes())
            report, organized = output_paths(path.parents[2], path.parent.name)
            return sha256(report) == saved.report_sha256 and sha256(organized) == saved.organized_sha256
        except (OSError, ValueError):
            return False

    async def run(self, ctx: "StudyContext") -> Path:
        evidence = Evidence.model_validate_json(ctx.artifact.with_name("evidence.json").read_bytes())
        ai = AIArtifact.model_validate_json(ctx.artifact.with_name("ai_check.json").read_bytes())
        reading = Reading.model_validate_json(ctx.artifact.with_name("read_pdf.json").read_bytes())
        batch = BatchRecord.model_validate_json((ctx.batch / "batch.json").read_bytes())
        original = (pairing_root(ctx.batch) / "input" / f"OPT{ctx.code[3:]}.json").read_bytes()
        schema = ctx.batch / batch.schema_copy
        report = build_report(evidence, ai)
        files = report.get("files") or {}
        formatted = await format_output(original.decode(json.detect_encoding(original)), schema.read_bytes().decode("utf-8-sig"),
                                        files.get("d2d_json", f"OPT{ctx.code[3:]}.json"))
        data = original if formatted["status"] == "unchanged" else formatted["text"].encode("utf-8")
        report.update(batch_id=ctx.batch.name, study_code=ctx.code, schema_name=batch.schema_name,
                      schema_sha256=sha256(schema), models=ctx.settings.models.model_dump(),
                      prompt_versions={"ocr": reading.ocr_prompt_version, "validator": ai.prompt_version,
                                       "second_opinion": ai.prompt_version if ctx.settings.models.second_opinion else None},
                      ocr_pages=reading.ocr_pages, uncertain_pages=reading.uncertain_pages, formatted_output=formatted,
                      **metrics(ctx.batch, ctx.code))
        report_path, organized_path = output_paths(ctx.batch, ctx.code)
        write_bytes(organized_path, data)
        write_json(report_path, RootModel[dict[str, Any]](report))
        marker = Outputs(scope=ctx.code, input_hash=ctx.input_hash, report_sha256=sha256(report_path),
                         organized_sha256=sha256(organized_path))
        return write_json(ctx.artifact, marker)
