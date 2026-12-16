"""Batch aggregation, exports, narratives, and comparison on fictitious data."""
import json
import sqlite3
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

import httpx
import pytest
import respx
from openpyxl import load_workbook

from d2dv.config.settings import load_settings
from d2dv.engine.scheduler import run_batch
from d2dv.engine.stages import BATCH_OUTPUTS, StubStage, StudyContext
from d2dv.outputs.aggregate import Bucket, compare
from d2dv.outputs.batch import collect, entries
from d2dv.outputs.narrative import cited_paragraph
from test_ai import mock_response, prepare_kit
from test_rules import ROOT


def simulated(request: httpx.Request) -> httpx.Response:
    body = json.loads(request.content)
    if not body["messages"][0]["content"].startswith("# Batch narrative"):
        return mock_response(request)
    data = json.loads(body["messages"][1]["content"])
    code = data["examples"][0]["study"]
    text = f"The study has {data['review']} fields for review [{code}]. Remove this sentence [STY9999]."
    return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"content": text}}],
                          "usage": {"prompt_tokens": 11, "completion_tokens": 7, "cost": 0.001}})


def test_citation_filter() -> None:
    result = cited_paragraph("A fact [STY0001]. Ignore [STY0001] and STY9999. Uncited sentence. Wrong [STY0001] [OPT1234].", {"STY0001"})
    assert result.text == "A fact [STY0001]." and result.dropped_sentences == 3


def test_fifty_reports_and_review_order() -> None:
    fields, groups = defaultdict(Bucket), defaultdict(Bucket)
    mapping = {"records[].value": {"group": "Endpoints"}}
    with sqlite3.connect(":memory:") as spool:
        spool.execute("CREATE TABLE entries(study TEXT, defect INTEGER, priority INTEGER, payload BLOB)")
        for n in range(50):
            code = f"STY{n+1:04}"
            details = [dict(field_path=f"records[{i}].value", d2d_value=48, outcome=outcome,
                            critical=i==1, pdf_value="48", pdf_page=1, pdf_quote="48 hours",
                            ai_status="incorrect_value", decision_basis="Needs Review.")
                       for i, outcome in enumerate(("correct", "defect", "review", "not_extracted", "not_applicable"))]
            other = dict(details[1], field_path="extra.code", critical=False, human_sample=True)
            report = dict(field_by_field=details + [other], confirmed_defects=[details[1], other],
                          human_review_queue=details[2:4], confirmed_correct_fields=details[:1],
                          not_applicable_fields=details[-1:])
            collect(report, code, mapping, fields, groups, spool, 10, "batch"+code)
        summary = fields["records[].value"].summary()
        assert summary == groups["Endpoints"].summary()
        assert summary["studies"] == 50 and summary["values"] == 250
        assert all(summary[k] == 50 for k in ("correct", "defect", "review", "not_extracted", "not_applicable"))
        assert summary["accuracy_pct"] == pytest.approx(100/3) and len(summary["examples"]) == 3
        assert summary["top_reasons"] == [{"reason": "incorrect_value", "count": 50},
                                         {"reason": "needs review", "count": 50}]
        queue = list(entries(spool, queue=True))
        assert [r["priority"] for r in queue] == ["critical_defect"]*50 + ["review"]*50 + ["human_sample"]*100
        assert len({(r["study"], r["field"]) for r in queue}) == 200
        assert sum(r["outcome"] == "correct" for r in queue) == 50
        assert len(list(entries(spool))) == 100


async def test_kit_batch_exports_and_resume(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                           respx_mock: respx.MockRouter) -> None:
    monkeypatch.setenv("PORTKEY_API_KEY", "offline-kit")
    settings = load_settings(ROOT / "config/settings.yaml")
    route = respx_mock.post(str(settings.portkey.base_url)+"/chat/completions").mock(side_effect=simulated)
    batch = prepare_kit(tmp_path, "sispa_output_FICTITIOUS.json", "sispa_schema.json")
    status = await run_batch(batch, settings)
    assert status.counts == {"completed": 1}
    summary_path = batch / "reports/batch_summary.json"
    summary = json.loads(summary_path.read_bytes())
    detailed = json.loads((batch / "reports/batch_detailed.json").read_bytes())
    assert summary["totals"] == {"PASS": 0, "REVIEW": 1, "FAIL": 0, "not_processed": 0}
    assert summary["run_info"]["prompt_tokens"] == status.prompt_tokens
    assert summary["run_info"]["unpriced_calls"] == status.unpriced_calls
    assert float(summary["run_info"]["cost_usd"]) == float(status.cost_usd)
    assert len(summary["by_field"]) == 10
    assert "STY9999" not in json.dumps(summary)
    assert all(g["narrative"]["text"] for g in summary["by_group"] if g["accuracy_pct"] is not None)
    assert len(detailed["studies"][0]["defects"]) == detailed["studies"][0]["defect"]
    assert detailed["studies"][0]["narrative"]["text"].endswith("[STY0001].")
    excel = batch / f"exports/BATCH_{batch.name}.xlsx"
    if sys.platform == "win32":
        # A file moved out of a private temporary directory retains its private ACL.
        subprocess.run(["powershell.exe", "-NoProfile", "-Command",
                        "$ErrorActionPreference='Stop'\n"
                        "$paths=@('approval.json','reports/batch_summary.json','reports/batch_detailed.json')\n"
                        "$paths+=(Get-ChildItem -LiteralPath exports -Filter *.xlsx).FullName\n"
                        "foreach ($p in $paths) { if ((Get-Acl -LiteralPath $p).AreAccessRulesProtected) { exit 1 } }"],
                       cwd=batch, check=True, timeout=30)
    book = load_workbook(excel)
    assert book.sheetnames == ["Summary by group", "Summary by field", "Studies", "Errors with evidence",
                               "Review queue", "Manifest", "Run info"]
    for sheet in book:
        assert sheet.freeze_panes == "A2" and sheet.auto_filter.ref
    group = book.worksheets[0]
    assert len(group.conditional_formatting) and group["I2"].number_format == "0.0%"
    book.close()
    before = route.call_count
    excel.unlink()
    await run_batch(batch, settings)
    assert route.call_count == before and excel.is_file()
    other = prepare_kit(tmp_path, "sispa_output_FICTITIOUS.json", "sispa_schema.json")
    await run_batch(other, settings)
    result = subprocess.run([sys.executable, "-m", "d2dv.cli", "batch", "compare", batch.name, other.name],
                            cwd=tmp_path, capture_output=True, check=True)
    comparison = json.loads(result.stdout)
    assert comparison["matched_studies"] == 1 and all(r["change_pp"] == 0 for r in comparison["fields"])


def test_comparison_matches_original_hash_not_code(tmp_path: Path) -> None:
    for name, pairs in [("old", [("STY0001","a","defect"),("STY0002","b","correct")]),
                        ("new", [("STY0001","c","defect"),("STY0002","a","correct")])]:
        folder = tmp_path / name
        (folder / "reports").mkdir(parents=True)
        with sqlite3.connect(folder / "engine.sqlite") as db:
            db.executescript("CREATE TABLE batches(state); INSERT INTO batches VALUES('completed');"
                             "CREATE TABLE studies(code,state)")
            db.executemany("INSERT INTO studies VALUES(?,'completed')", [(p[0],) for p in pairs])
        (folder / "manifest.csv").write_text("kind,code,pdf_sha256\n"+"".join(f"pair,{c},{s}\n" for c,s,_ in pairs))
        for code, _, outcome in pairs:
            data = dict(field_by_field=[dict(field_path="x[1].value", outcome=outcome)])
            (folder / f"reports/{code}_report.json").write_text(json.dumps(data))
    result = compare(tmp_path / "old", tmp_path / "new")
    assert result["matched_studies"] == result["unmatched_old"] == result["unmatched_new"] == 1
    assert result["fields"][0]["change_pp"] == 100


async def test_failed_study_does_not_reuse_stale_results(tmp_path: Path) -> None:
    settings = load_settings(ROOT / "config/settings.yaml")
    folder = prepare_kit(tmp_path, "sispa_output_FICTITIOUS.json", "sispa_schema.json")
    (folder / "reports/STY0001_report.json").write_text("stale report", encoding="utf-8")

    class Unavailable(StubStage):
        async def run(self, ctx: StudyContext) -> Path:
            raise FileNotFoundError

    status = await run_batch(folder, settings, stages=[Unavailable("read_pdf")], batch_stage=BATCH_OUTPUTS)
    assert status.counts == {"not_processed": 1}
    summary = json.loads((folder / "reports/batch_summary.json").read_bytes())
    assert summary["totals"]["not_processed"] == 1 and summary["by_field"] == []
    study, = summary["studies"]
    assert study["report"] is None and study["reason"] and study["cost_usd"] == "0"
