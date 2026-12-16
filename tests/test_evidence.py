"""Audited report parity, final decisions, independent review and viewer acceptance."""
import base64
import json
import re
import shutil
import subprocess
from pathlib import Path

import httpx
import pytest
import respx

from d2dv.ai.stage import Verdict
from d2dv.config.settings import load_settings
from functools import partial
from d2dv.engine.scheduler import run_batch as run_pipeline
from d2dv.engine.stages import StubStage
from d2dv.evidence.checks import FieldResult, Pages, consistency, decision, verify
from d2dv.evidence.stage import merge_second
from d2dv.rules.checks import FieldProof
from d2dv.rules.node_bridge import final_report, format_output
from test_ai import mock_response, prepare_kit
from test_rules import CASES, KITS, ROOT

run_batch = partial(run_pipeline, batch_stage=StubStage("batch_outputs"))


@pytest.mark.parametrize("kit,output,schema", CASES)
async def test_report_bridge_matches_golden(kit: str, output: str, schema: str | None) -> None:
    golden = ROOT / "tests/golden"
    stage1 = json.loads((golden / f"{kit}_stage1.json").read_bytes())
    units = json.loads((golden / f"{kit}_units.json").read_bytes())
    answers = [{"output": {"field_verdicts": [dict(field=f, status="correct", pdf_quote="", explanation="x")
               for f in unit["fields_to_check"]]}} for unit in units]
    actual = await final_report(stage1, units, answers)
    expected = json.loads((golden / f"{kit}_report_ai_all_correct.json").read_bytes())
    for data in (actual, expected):
        data.pop("generated_at")
    assert actual == expected


def field(path: str = "value", critical: bool = True) -> FieldResult:
    return FieldResult(field_path=path, record_family="results", d2d_value=7, critical=critical, checked_by="ai")


def verdict(status: str = "incorrect_value", quote: str = "The endpoint was 48 h",
            value: str = "48 h", page: int = 1) -> Verdict:
    return Verdict(field="value", status=status, pdf_quote=quote, pdf_value=value,
                   pdf_page=page, explanation="Synthetic comparison.")


def proof() -> FieldProof:
    return FieldProof(presence="present", cited_pages=[], matched_pages=[], uncertain_pages=[])


def test_quote_value_location_and_ocr() -> None:
    pages = Pages(["Other text", "The endpoint was 48 h"], [], [], 92)
    result = verify(field(), verdict("correct"), proof(), pages)
    assert (result.outcome, result.pdf_page, result.proof_type) == ("correct", 2, "ai_quote_verified")
    assert verify(field(), verdict(value="8 h"), proof(), pages).outcome == "review"
    assert verify(field(), verdict(quote="invented"), proof(), pages).outcome == "review"
    assert verify(field(), verdict(), proof(), Pages(["The endpoint was 48 h"], [], [1], 92)).outcome == "review"
    reading = ["Measured concentration was 45 mg/L"]
    almost = verdict(quote="Measured concentratlon was 45 mg/L", value="45 mg/L")
    assert verify(field(), almost, proof(), Pages(reading, [1], [], 92)).outcome == "defect"
    assert verify(field(), almost, proof(), Pages(reading, [], [], 92)).outcome == "review"
    assert verify(field(), almost, proof(), Pages(reading, [1], [], 100)).outcome == "review"


def test_second_opinion_and_thresholds() -> None:
    pages = Pages(["The endpoint was 48 h"], [], [], 92)
    first = verdict()
    row = verify(field(), first, proof(), pages)
    row.first_opinion = first
    merge_second(row, verdict("wrong_mapping"), proof(), pages)
    assert row.proof_type == "two_models" and decision([row], False, 2) == "FAIL"
    for second in [verdict("correct"), verdict(quote="invented")]:
        merge_second(row, second, proof(), pages)
        assert row.first_opinion == first and row.second_opinion == second
        assert row.outcome == "review" and decision([row], False, 2) == "REVIEW"
    assert decision([row], True, 2) == "FAIL"
    ok = field(critical=False).resolve("correct", "code", "Verified.")
    bad = field(critical=False).resolve("defect", "code", "Rule finding.")
    assert decision([ok]*49 + [bad], False, 2) == "PASS"
    assert decision([ok]*48 + [bad], False, 2) == "REVIEW"


@pytest.mark.parametrize("size,expected", [(2, 2), (5, 5), (6, 1)])
def test_conflicting_verdicts(size: int, expected: int) -> None:
    rows = [field(f"results[{i}].value").resolve("correct", "ai_quote_verified", "Verified.") for i in range(size)]
    rows[0].resolve("defect", "ai_quote_verified", "Verified.")
    consistency(rows, {r.field_path: proof() for r in rows})
    assert sum(r.outcome == "review" for r in rows) == expected


async def test_formatter_preserves_numeric_lexemes_and_extra_fields() -> None:
    source = '{"first":1.23000e+03,"extra":9007199254740993123}'
    formatted = await format_output(source, '{"properties":{"first":{},"absent":{}}}', "kit.json")
    assert formatted["values_unchanged_check"] == "passed"
    assert "1.23000e+03" in formatted["text"] and "9007199254740993123" in formatted["text"]
    assert json.loads(formatted["text"])["absent"] is None


@pytest.mark.parametrize("different_model", [False, True])
async def test_real_engine_critical_opinion(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                           respx_mock: respx.MockRouter, different_model: bool, caplog) -> None:
    monkeypatch.setenv("PORTKEY_API_KEY", "kit-only")
    settings = load_settings(ROOT / "config/settings.yaml")
    if different_model:
        settings = settings.model_copy(update={"models": settings.models.model_copy(update={
            "second_opinion": "@fixture/independent"})})
    calls = []
    def respond(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        response = mock_response(request)
        if "response_format" not in payload:
            return response
        body = response.json()
        message = body["choices"][0]["message"]
        rows = json.loads(message["content"])["field_verdicts"]
        calls.append((payload["model"], [r["field"] for r in rows]))
        for row in rows:
            if row["field"] == "StudyID":
                row.update(status="wrong_mapping", pdf_quote="FX-2024-0117", pdf_value="FX-2024-0117", pdf_page=1)
        message["content"] = json.dumps({"field_verdicts": rows})
        return httpx.Response(200, json=body)
    respx_mock.post(str(settings.portkey.base_url) + "/chat/completions").mock(side_effect=respond)
    folder = prepare_kit(tmp_path, "sispa_output_FICTITIOUS.json", "sispa_schema.json")
    assert (await run_batch(folder, settings)).counts == {"completed": 1}
    report_path = folder / "reports/STY0001_report.json"
    report = json.loads(report_path.read_bytes())
    row = next(r for r in report["confirmed_defects"] if r["field_path"] == "StudyID")
    assert row["proof_type"] == ("two_models" if different_model else "one_model")
    assert report["decision"] == "FAIL"
    if different_model:
        assert calls[-1] == ("@fixture/independent", ["StudyID"]) and row["second_opinion"]
    before = len(calls)
    report_path.unlink()
    await run_batch(folder, settings)
    assert len(calls) == before and report_path.is_file()
    assert caplog.text.count("second_opinion=unconfigured") == int(not different_model)


async def test_generated_report_opens_in_viewer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                respx_mock: respx.MockRouter) -> None:
    browser = next((p for p in [shutil.which("chromium"), shutil.which("google-chrome"), shutil.which("msedge"),
                    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"] if p and Path(p).is_file()), None)
    if browser is None:
        pytest.skip("Chromium or Edge is required for viewer acceptance")
    monkeypatch.setenv("PORTKEY_API_KEY", "kit-only")
    settings = load_settings(ROOT / "config/settings.yaml")
    respx_mock.post(str(settings.portkey.base_url) + "/chat/completions").mock(side_effect=mock_response)
    folder = prepare_kit(tmp_path, "sispa_output_FICTITIOUS.json", "sispa_schema.json")
    await run_batch(folder, settings)
    data = (folder / "reports/STY0001_report.json").read_bytes()
    source = (ROOT / "reference/front/validator_page_v5.html").read_text(encoding="utf-8")
    # Exercise the original file-drop handler and FileReader without any network service.
    harness = """<script>
const dt = new DataTransfer();
dt.items.add(new File([Uint8Array.from(atob('PAYLOAD'), c => c.charCodeAt(0))], 'report.json'));
document.querySelector('[data-slot=report]').dispatchEvent(new DragEvent('drop', {dataTransfer:dt}));
</script>""".replace("PAYLOAD", base64.b64encode(data).decode())
    page = tmp_path / "viewer.html"
    page.write_text(source.replace("</body>", harness + "</body>"), encoding="utf-8")
    proc = subprocess.run([browser, "--headless", "--disable-gpu", "--no-sandbox", "--disable-background-networking",
                           "--host-resolver-rules=MAP * ~NOTFOUND",
                           "--no-first-run", "--disable-extensions", "--virtual-time-budget=5000", "--dump-dom",
                           "--user-data-dir=" + str(tmp_path / "browser"), page.as_uri()],
                          capture_output=True, timeout=45)
    dom = proc.stdout.decode("utf-8", errors="replace")
    assert proc.returncode == 0 and re.search(r'id="tFields"[^>]*>Values \(10\)', dom) is not None
    assert ">" + json.loads(data)["decision"] + "</" in dom
