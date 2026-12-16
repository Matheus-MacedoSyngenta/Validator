"""Phase 9 local CLI acceptance on the fictitious SISPA kit."""
import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
import respx
from openpyxl import Workbook

from d2dv.config.settings import load_settings
from d2dv.engine.scheduler import run_batch
from d2dv.ingest.batch import ApprovalError
from d2dv.outputs.evaluation import compare_n8n, import_gold, score_gold, score_reports
from test_ai import prepare_kit
from test_batch_outputs import simulated
from test_rules import ROOT


def command(directory: Path, *args: str) -> dict:
    result = subprocess.run([sys.executable, "-m", "d2dv.cli", *args], cwd=directory,
                            timeout=30, text=True, capture_output=True, check=True)
    return json.loads(result.stdout)


def workbook(path: Path, rows: list[tuple]) -> None:
    book = Workbook()
    book.active.append(("study code", "field path", "human truth"))
    for row in rows:
        book.active.append(row)
    book.save(path)
    book.close()


def test_compare_exact_paths_and_both_reasons(tmp_path: Path) -> None:
    old = ROOT / "tests/golden/sispa_report_ai_all_correct.json"
    data = json.loads(old.read_bytes())
    old_rate = data["field_by_field"][0]["final_result"]
    first = data["field_by_field"][0]["field_path"]
    data["field_by_field"] = [dict(field_path=first, outcome="defect"),
                             dict(field_path="records[2].value", outcome="correct", reason="Code verified.")]
    data["human_review_queue"] = []
    data["confirmed_defects"] = [dict(field_path=first, outcome="defect", decision_basis="Verified defect.")]
    new = tmp_path / "report.json"
    new.write_text(json.dumps(data))
    comparison = command(tmp_path, "compare-n8n", str(old), str(new))
    rows = {r["field_path"]: r for r in comparison["fields"]}
    assert old_rate == "needs_human_review"
    assert rows[first]["n8n"]["result"] == "review" and rows[first]["n8n"]["reason"]
    assert rows[first]["new"] == {"result":"defect", "reason":"Verified defect."}
    assert rows["records[2].value"]["n8n"]["result"] == "absent"
    assert any(r["new"]["result"] == "absent" for r in rows.values())
    assert compare_n8n(old, old)["different"] == 0


def test_precision_and_recall_on_partial_legacy_coverage(tmp_path: Path) -> None:
    report = {"field_by_field": [
        {"field_path": field, "final_result": "confirmed_defect", "d2d_value": value}
        for field, value in (("a", 0), ("b", "N/A"), ("c", 1))
    ]}
    (tmp_path / "STY0002_report.json").write_text(json.dumps([{"json": report}]))
    labels = [("STY0002", path, truth) for path, truth in [
        ("a", "not in pdf"), ("b", "not in pdf"), ("c", "incorrect"),
        ("d", "incorrect"), ("e", "incorrect"), ("f", "correct")
    ]]
    result = score_reports(tmp_path, labels, {"STY0002"})
    assert result["overall"] == dict(tp=2, fp=1, fn=2, tn=1, unmatched=3, unscored=0,
                                     precision_pct=pytest.approx(200/3), recall_pct=50)
    assert result["matched_fields"] == 3 and result["scored_fields"] == 6


async def test_gold_cli_scoring_and_import_atomicity(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                      respx_mock: respx.MockRouter) -> None:
    settings = load_settings(ROOT / "config/settings.yaml")
    monkeypatch.setenv("PORTKEY_API_KEY", "offline-fixture")
    respx_mock.post(str(settings.portkey.base_url)+"/chat/completions").mock(side_effect=simulated)
    batch = prepare_kit(tmp_path, "sispa_output_FICTITIOUS.json", "sispa_schema.json")
    await run_batch(batch, settings)
    book = tmp_path / "gold.xlsx"
    workbook(book, [("STY0001", "StudyID", "incorrect"), ("STY0001", "StudyDirector", "not in pdf"),
                    ("STY0001", "LaboratoryName", "not in pdf"), ("STY0001", "missing.path", "incorrect"),
                    ("STY0001", "unresolved.path", "not in pdf")])
    assert command(tmp_path, "gold", "import", str(book)) == {"imported_fields": 5, "studies": 1}
    workbook(book, [("STY0001","StudyID","correct"), ("STY0001","StudyID","incorrect")])
    with pytest.raises(ApprovalError, match="Duplicate"):
        import_gold(book, batch.parent)
    score = command(tmp_path, "gold", "score", batch.name)
    # The empty, required StudyDirector field has a confirmed structural defect.
    # The human label accepts the absence, so this is a false positive.
    assert score["overall"] == dict(tp=0, fp=1, fn=3, tn=0, unmatched=2, unscored=1, precision_pct=0, recall_pct=0)
    assert [r["field_path"] for r in score["unmatched_fields"]] == ["missing.path", "unresolved.path"]
    assert score["matched_fields"] == 3 and score["scored_fields"] == 4
    assert score["review_marks"]["adjudicated"] == 0
    assert sum(v["fn"] for v in score["by_group"].values()) == 3
    assert score_gold(batch) == score
    n8n = tmp_path / "baseline"
    n8n.mkdir()
    (n8n / "STY0001_report.json").write_bytes((ROOT / "tests/golden/sispa_report_ai_all_correct.json").read_bytes())
    baseline = command(tmp_path, "gold", "score", batch.name, "--n8n-reports", str(n8n))["n8n"]
    assert baseline["scored_fields"] == 4 and baseline["overall"]["fn"] == 3
    workbook(book, [("STY9999","StudyID","correct")])
    import_gold(book, batch.parent)
    with pytest.raises(ApprovalError, match="outside"):
        score_gold(batch)
    with sqlite3.connect(batch.parent / "gold.sqlite") as db:
        assert db.execute("SELECT count(*) FROM labels WHERE batch=?", (batch.name,)).fetchone()[0] == 5
