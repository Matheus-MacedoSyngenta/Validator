"""Regression, evidence and phase-boundary tests on fictitious inputs."""

import json
from pathlib import Path
from typing import Any

import pytest

from d2dv.config.settings import load_settings
from d2dv.engine.scheduler import run_batch
from d2dv.engine.stages import STAGES
from d2dv.ingest.batch import approve_batch, create_batch
from d2dv.ingest.sources import UploadSource
from d2dv.rules.checks import Checks, proof
from d2dv.rules.node_bridge import BridgeError, run_audited
from d2dv.rules.stage import RulesArtifact

ROOT = Path(__file__).resolve().parents[1]
KITS = ROOT / "tests/kits"
CASES = [
    ("acute", "d2d_output_FICTITIOUS.json", None),
    ("fish", "iuclid_fish_output_FICTITIOUS.json", "fish_schema.json"),
    ("generic", "generic_v3_output_FICTITIOUS.json", None),
    ("sispa", "sispa_output_FICTITIOUS.json", "sispa_schema.json"),
]


@pytest.mark.parametrize(("kit", "output", "schema_file"), CASES)
async def test_exact_stage1_parity_and_field_coverage(kit: str, output: str, schema_file: str | None) -> None:
    pages = json.loads((KITS / "pages_text.json").read_bytes())
    schema_text = (KITS / schema_file).read_bytes().decode() if schema_file else None
    inputs = {"text": pages, "d2d": json.loads((KITS / output).read_bytes()),
              "scanned_pages": [], "ocr_pages": [], "uncertain_pages": [], "ocr_status": "not needed"}
    norm = {"pdf_file_name": "a.pdf", "json_file_name": "b.json", "d2d_schema_file": schema_file,
            "d2d_schema_text": schema_text, "run_ai_confirmation": "Yes"}
    result = await run_audited(inputs, norm, inventory=True)
    expected = json.loads((ROOT / f"tests/golden/{kit}_stage1.json").read_bytes())
    for report in (result["stage1"]["report"], expected["report"]):
        del report["generated_at"]
    assert result["stage1"] == expected
    checks = Checks(pages, [], schema_text)
    checks.evaluate(result["stage1"], result["field_findings"])
    units = json.loads((ROOT / f"tests/golden/{kit}_units.json").read_bytes())
    for unit in units:
        for field in unit["inventory"]:
            assert field["field_path"] in checks.fields
    assert sum(checks.counts().values()) == len(checks.fields)
    if kit in {"fish", "sispa"}:
        assert checks.counts()["none"] == len(checks.fields)
    else:
        assert checks.counts()["strong"] > 0 and checks.counts()["weak"] > 0
    if kit == "fish":
        assert any(f.presence == "absent" for f in checks.fields.values())


def evaluate(data: dict[str, Any], schema: dict[str, Any] | None = None,
             uncertain: tuple[int, ...] = ()) -> Checks:
    pages = ["A distinctive observation. The dose was 4,8 µg/L; study duration: 48 h. Result: >100 mg/L.",
             "This page contains a separate finding and 1 mg/L."]
    checks = Checks(pages, list(uncertain), json.dumps(schema) if schema else None)
    checks.evaluate({"d2d": data, "stage1_findings": []}, [])
    return checks


def test_location_normalization_and_page_existence() -> None:
    checks = evaluate({"a": {"provenance": {"page": "1 of 22"}, "dose": "4.8 ug/L", "short": "48",
                             "other": "separate finding", "comment": "A distinctive observation"},
                       "b": {"pdf_page": "2, 9", "value": "1 mg/L"}})
    fields = checks.fields
    assert fields["a.dose"].strength == fields["a.comment"].strength == "strong"
    assert fields["a.short"].strength == "weak"
    assert fields["a.other"].strength == "none" and fields["a.other"].matched_pages == []
    assert [f.result_class for f in checks.findings if f.field_path == "a.other"] == ["sampled_defect"]
    assert any(f.field_path == "b.pdf_page" and f.validation_status == "evidence_mismatch" for f in checks.findings)
    assert proof("4.8", "14.8 4.80 -4.8 >4.8") == "none"
    assert proof("4.8", "4.8/4.8/4.8") == "weak"
    assert proof("4.8", "4.8/4.8") == "strong"
    assert proof("4", "4mg/l", "mg/L") == "strong"


def test_uncertain_and_no_page() -> None:
    checks = evaluate({"v": {"value": "A distinctive observation", "pdf_page": 1},
                       "uncited": "A distinctive observation"}, uncertain=(1,))
    assert checks.fields["v.value"].strength == checks.fields["uncited"].strength == "none"
    assert checks.fields["v.value"].uncertain_pages == [1]
    assert all(f.result_class == "review" for f in checks.findings)
    assert not any(f.field_path == "uncited" for f in checks.findings)


def test_coherence_and_schema() -> None:
    schema = {"$defs": {"unit": {"type": "string", "enum": ["mg/L"]}},
              "allOf": [{"required": ["missing_block", "empty", "zero"], "properties": {
                  "dose_unit": {"$ref": "#/$defs/unit"}, "missing_block": {"type": "object", "properties": {
                      "name": {"type": "string"}}}, "empty": {"type": "string"},
                  "zero": {"anyOf": [{"type": "number"}, {"type": "null"}]}}}]}
    checks = evaluate({"dose_numeric": 4.9, "dose_literal": "4,8", "dose_unit": "unknown",
                       "level_numeric": 100, "level_literal": "at or above 100 mg/L",
                       "x_numeric": 2, "x_literal": "2", "x_qualifier": "≥",
                       "zero": 0, "empty": "  "}, schema)
    assert {(f.field_path, f.validation_status) for f in checks.findings} == {
        ("dose_numeric", "numeric_literal_mismatch"), ("dose_unit", "not_in_allowed_values"),
        ("level_numeric", "qualified_numeric"), ("x_numeric", "qualified_numeric"),
        ("missing_block", "required_block_missing"), ("empty", "required_field_empty")}
    assert checks.fields["missing_block.name"].presence == "absent"
    assert all(f.result_class == "final_defect" for f in checks.findings)


def test_alternative_branch_and_array_paths() -> None:
    schema = {"properties": {"records": {"type": "array", "items": {"anyOf": [
        {"type": "object", "properties": {"kind": {"const": "a"}, "name": {"type": "string"}}, "required": ["name"]},
        {"type": "object", "properties": {"kind": {"const": "b"}, "amount": {"type": "number"}}, "required": ["amount"]},
    ]}}}}
    checks = evaluate({"records": [{"sample_id": "S", "kind": "a", "name": "abc"},
                                    {"sample_id": "S", "kind": "b", "amount": 0}]}, schema)
    assert not checks.findings
    assert "records[S].amount" not in checks.fields and "records[S~1].amount" in checks.fields


async def test_bridge_timeout_is_safe() -> None:
    with pytest.raises(BridgeError, match="time limit"):
        await run_audited({"text": [], "d2d": {}}, {}, timeout=0)


async def test_batch_run_persists_rules(tmp_path: Path) -> None:
    pdf = KITS / "study_FICTITIOUS_FICTA-001.pdf"
    output = tmp_path / "fixture.json"
    output.write_text(json.dumps({"source_file": pdf.name, "dose_numeric": 49, "dose_literal": "48"}),
                      encoding="utf-8")
    schema = tmp_path / "template.json"
    schema.write_text(json.dumps({"properties": {"required_value": {"type": "string"}},
                                 "required": ["required_value"]}), encoding="utf-8")
    folder = create_batch([UploadSource([pdf, output])], schema, batches=tmp_path / "batches")
    approve_batch(folder.name, batches=folder.parent)
    result = await run_batch(folder, load_settings(ROOT / "config/settings.yaml"), stages=STAGES[:2])
    assert result.counts == {"completed": 1}
    artifact = folder / "work/STY0001/rules.json"
    report = RulesArtifact.model_validate_json(artifact.read_bytes())
    assert report.audited_report["files"]["pdf"] == pdf.name
    assert report.field_proofs["required_value"].presence == "absent"
    assert {f.validation_status for f in report.stage1_findings} >= {"required_field_empty", "numeric_literal_mismatch"}


async def test_malformed_record_array_has_explicit_structural_finding() -> None:
    inputs = {"text": ["Readable synthetic filler. " * 20], "d2d": {"materials": {"name": "fixture"}},
              "scanned_pages": [], "ocr_pages": [], "uncertain_pages": [], "ocr_status": "not needed"}
    norm = {"pdf_file_name": "a.pdf", "json_file_name": "b.json", "d2d_schema_file": None,
            "d2d_schema_text": None, "run_ai_confirmation": "Yes"}
    audited = await run_audited(inputs, norm, inventory=True)
    checks = Checks(inputs["text"], [], None)
    checks.evaluate(audited["stage1"], audited["field_findings"])
    assert checks.fields["materials.name"].presence == "present"
    assert any(f.field_path == "materials" and f.result_class == "final_defect" for f in checks.findings)
    assert audited["stage1"]["report"]["input_control"][0]["result"] == "FAIL"
