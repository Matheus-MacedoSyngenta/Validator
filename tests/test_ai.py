"""Phase 5 acceptance with the real engine, kit PDFs and a mocked Portkey transport."""
import asyncio
import json
import re
from collections import Counter
from pathlib import Path
from typing import Any

import respx

import httpx
import pytest

from d2dv.ai.selection import critical_paths, sample_batch, select
from d2dv.ai.stage import AIArtifact, parse_verdicts
from d2dv.ai.units import selected_units
from d2dv.config.settings import load_settings
from functools import partial
from d2dv.engine.scheduler import run_batch as run_pipeline
from d2dv.engine.stages import StubStage
from d2dv.ingest.batch import approve_batch, create_batch
from d2dv.ingest.sources import UploadSource
from d2dv.portkey.client import ChatResult, Usage
from d2dv.rules.checks import FieldProof
from d2dv.rules.node_bridge import review_units
from test_rules import CASES, KITS, ROOT

run_batch = partial(run_pipeline, batch_stage=StubStage("batch_outputs"))


@pytest.mark.parametrize("kit,output,schema_file", CASES)
async def test_audited_units(kit: str, output: str, schema_file: str | None) -> None:
    golden = ROOT / "tests/golden"
    stage1 = json.loads((golden / f"{kit}_stage1.json").read_bytes())
    assert await review_units(stage1) == json.loads((golden / f"{kit}_units.json").read_bytes())


def test_selection_and_sample(tmp_path: Path) -> None:
    paths = critical_paths()
    proofs = {k: FieldProof(strength=s, presence=p, cited_pages=[], matched_pages=[], uncertain_pages=[])
              for k, s, p in (("study.study_id", "strong", "present"),
                              ("organism_cohorts[X].latin_name", "none", "empty"),
                              ("StudyID", "none", "absent"), ("other", "strong", "present"),
                              ("free_text", "weak", "present"))}
    selection = select(proofs, paths, False)
    assert list(selection.values()) == [["critical"], ["critical", "none"], ["critical", "none"], [], ["weak"]]
    codes = [f"STY{i:04}" for i in range(11)]
    assert len(sample_batch(tmp_path, codes[:9], 0, False).studies) == 9
    assert len(sample_batch(tmp_path, codes[:10], 0, False).studies) == 1
    sample = sample_batch(tmp_path, codes, 10, False)
    assert len(sample.studies) == 2 and sample == sample_batch(tmp_path, codes[::-1], 10, False)
    assert sample_batch(tmp_path, codes, 10, True).studies == codes
    assert sample_batch(tmp_path, codes, 10, False).forced


async def test_split_after_including_rule_fields() -> None:
    data = {"metadata": {f"key_{i}": i for i in range(85)}}
    audited = await review_units(dict(d2d=data, pages=["Page one"], d2d_schema_text=""))
    paths = {"metadata." + k: ["full_check"] for k in data["metadata"]}
    units = selected_units(audited, paths, {}, ["Page one"], "")
    assert [len(u["inventory"]) for u in units] == [40, 40, 5]
    assert all("Page one" in u["page_context"] and u["pages_provided"] == [1] for u in units)


def prepare_kit(root: Path, output: str, schema_file: str | None) -> Path:
    pdf = root / "fixture.pdf"
    pdf.write_bytes((KITS / "study_FICTITIOUS_FICTA-001.pdf").read_bytes())
    copied = root / "fixture_output.json"
    copied.write_bytes((KITS / output).read_bytes())
    schema = KITS / schema_file if schema_file else root / "schema.json"
    if not schema_file:
        schema.write_text('{"type":"object","properties":{}}', encoding="utf-8")
    folder = create_batch([UploadSource([pdf, copied])], schema, batches=root / "batches")
    approve_batch(folder.name, True, batches=folder.parent)
    return folder


def mock_response(request: httpx.Request, invalid: bool = False) -> httpx.Response:
    body = json.loads(request.content)
    system, user = body["messages"][:2]
    if body.get("response_format"):
        assert system["role"] == "system" and "ONLY source of truth" in system["content"]
        assert body["response_format"]["json_schema"]["strict"] is True
        prompt = user["content"]
        assert prompt.startswith("RECORD PATH: ") and "=== PDF PAGE " in prompt
        fields = re.findall(r"^\d+\. field: (.+)$", prompt.split("FIELDS TO ASSESS (", 1)[1]
                            .split("PDF PAGES PROVIDED", 1)[0], re.M)
        assert 0 < len(fields) <= 40
        verdicts = [dict(field=f, status="unverifiable", pdf_page=None, pdf_quote="", pdf_value=None,
                         explanation="Simulated response.") for f in fields]
        text = json.dumps({"field_verdicts": verdicts})
        if invalid:
            text = '{"field_verdicts":[]}'
    else:
        pages = json.loads((KITS / "pages_text.json").read_bytes())
        asked = [int(p["text"].split()[2]) for p in user["content"] if p["type"] == "text"]
        text = json.dumps({"pages": [dict(page=n, text=pages[n-1]) for n in asked]})
    return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"content": text}}],
                                     "usage": {"prompt_tokens": 10, "completion_tokens": 5}})


def artifact(folder: Path) -> AIArtifact:
    return AIArtifact.model_validate_json((folder / "work/STY0001/ai_check.json").read_bytes())


@pytest.mark.parametrize("kit,output,schema_file", CASES)
async def test_kit_end_to_end(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, respx_mock: respx.MockRouter,
                              kit: str, output: str, schema_file: str | None) -> None:
    settings = load_settings(ROOT / "config/settings.yaml")
    monkeypatch.setenv("PORTKEY_API_KEY", "kit-only")
    active = peak = 0

    async def respond(request: httpx.Request) -> httpx.Response:
        nonlocal active, peak
        active += 1
        peak = max(active, peak)
        try:
            await asyncio.sleep(0.005)
            return mock_response(request)
        finally:
            active -= 1

    route = respx_mock.post(str(settings.portkey.base_url) + "/chat/completions").mock(side_effect=respond)
    folder = prepare_kit(tmp_path, output, schema_file)
    assert (await run_batch(folder, settings)).counts == {"completed": 1}
    result = artifact(folder)
    assert result.status == "done" and result.full_check
    assert result.selection.keys() == result.preliminary_verdicts.keys()
    assert result.usage.calls == result.usage.unpriced_calls == len(result.units)
    assert result.usage.prompt_tokens == 10 * result.usage.calls
    assert peak <= settings.parallel.ai_calls_per_study
    if len(result.units) > 1:
        assert peak > 1
    counts = Counter(reason for reasons in result.selection.values() for reason in reasons)
    print(kit, len(result.selection), dict(counts), len(result.units), result.usage.calls)
    before = route.call_count
    second = prepare_kit(tmp_path, output, schema_file)
    assert (await run_batch(second, settings)).counts == {"completed": 1}
    cached = artifact(second)
    assert cached.cache_hits == len(result.selection) and cached.usage.calls == 0
    assert cached.preliminary_verdicts == result.preliminary_verdicts and before == route.call_count


@pytest.mark.parametrize("fail_twice", [False, True])
async def test_repair_and_retry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                respx_mock: respx.MockRouter, fail_twice: bool) -> None:
    settings = load_settings(ROOT / "config/settings.yaml")
    monkeypatch.setenv("PORTKEY_API_KEY", "kit-only")
    folder = prepare_kit(tmp_path, "sispa_output_FICTITIOUS.json", "sispa_schema.json")
    calls = 0

    def respond(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        if json.loads(request.content).get("response_format"):
            calls += 1
            if calls == 2:
                assert "Repair" in json.loads(request.content)["messages"][-1]["content"]
            return mock_response(request, invalid=calls <= 1 + fail_twice)
        return mock_response(request)

    respx_mock.post(str(settings.portkey.base_url) + "/chat/completions").mock(side_effect=respond)
    await run_batch(folder, settings)
    result = artifact(folder)
    assert result.status == ("partial" if fail_twice else "done")
    assert calls == 2 and all(v.status == "unverifiable" for v in result.preliminary_verdicts.values())
    await run_batch(folder, settings)
    assert artifact(folder).status == "done" and calls == 2 + fail_twice


@pytest.mark.parametrize("kind", ["invalid_json", "duplicate", "wrong_page", "invalid_status", "omitted_field"])
def test_invalid_verdicts(kind: str) -> None:
    row: dict[str, Any] = dict(field="a", status="correct", pdf_quote="Example", pdf_page=1,
                               pdf_value="Example", explanation="Supported.")
    rows = [row, {**row, "field": "b"}]
    if kind == "duplicate":
        rows[1]["field"] = "a"
    if kind == "wrong_page":
        row["pdf_page"] = 9
    if kind == "invalid_status":
        row["status"] = "approved"
    if kind == "omitted_field":
        rows.pop()
    content = "{" if kind == "invalid_json" else json.dumps({"field_verdicts": rows})
    reply = ChatResult(text=content, finish_reason="stop", usage=Usage(prompt_tokens=1, completion_tokens=1))
    with pytest.raises(ValueError):
        parse_verdicts(reply, [{"field": "a"}, {"field": "b"}], [1])


async def test_schema_only_field_keeps_definition_and_record_context() -> None:
    schema = json.dumps({"properties": {"record": {"properties": {"unit": {
        "description": "Reported unit for the endpoint.", "enum": ["mg/L"]}}}}})
    audited = await review_units(dict(d2d={"record": {"name": "fixture"}}, pages=["fixture"],
                                      d2d_schema_text=schema))
    path = "record.unit"
    proof = FieldProof(presence="absent", cited_pages=[], matched_pages=[], uncertain_pages=[])
    unit, = selected_units(audited, {path: ["critical", "none"]}, {path: proof}, ["fixture"], schema)
    field, = unit["inventory"]
    assert field["presence"] == "absent" and field["field"] == "unit"
    assert field["definition"] and field["allowed"] == ["mg/L"]
    assert json.loads(unit["record_json"]) == {"name": "fixture"}


async def test_pause_on_budget_and_resume_with_partial_field_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, respx_mock: respx.MockRouter,
) -> None:
    settings = load_settings(ROOT / "config/settings.yaml")
    settings = settings.model_copy(update={"parallel": settings.parallel.model_copy(update={"ai_calls_per_study": 1}),
                                           "budget": settings.budget.model_copy(update={"max_usd_per_batch": 1})})
    monkeypatch.setenv("PORTKEY_API_KEY", "kit-only")
    folder = prepare_kit(tmp_path, "generic_v3_output_FICTITIOUS.json", None)

    def respond(request: httpx.Request) -> httpx.Response:
        body = mock_response(request).json()
        body["usage"]["cost"] = int("response_format" in json.loads(request.content))
        return httpx.Response(200, json=body)

    respx_mock.post(str(settings.portkey.base_url) + "/chat/completions").mock(side_effect=respond)
    paused = await run_batch(folder, settings)
    assert paused.state == "paused_budget" and paused.cost_usd == 1
    assert not (folder / "work/STY0001/ai_check.json").exists()
    raised = settings.model_copy(update={"budget": settings.budget.model_copy(update={"max_usd_per_batch": 100})})
    final = await run_batch(folder, raised, action="resume")
    report = artifact(folder)
    assert final.counts == {"completed": 1} and report.cache_hits > 0
    assert final.cost_usd == len(report.units) == report.usage.calls + 1


async def test_links_for_fields_originally_reserved_for_rules() -> None:
    data = {"materials": [{"material_id": "M1", "name": "fixture"}],
            "metadata": {"material_ids": ["M1", "M2"]}}
    audited = await review_units(dict(d2d=data, pages=["fixture"], d2d_schema_text=""))
    unit, = selected_units(audited, {"metadata.material_ids": ["full_check"]}, {}, ["fixture"], "")
    links = json.loads(unit["linked_records_json"])
    assert links["M1"] == data["materials"][0]
    assert links["M2"] == "NOT FOUND in this output"
