"""Page selection, OCR payload and end-to-end reading on fictitious PDFs."""

import base64
import json
import subprocess
import sys
from decimal import Decimal
from pathlib import Path

import httpx
import pymupdf
import pytest
import respx

from d2dv.config.settings import load_settings
from d2dv.engine.scheduler import run_batch
from d2dv.engine.stages import STAGES
from d2dv.ingest.batch import approve_batch, create_batch
from d2dv.ingest.sources import UploadSource
from d2dv.reading.ocr import MARK, transcriptions
from d2dv.reading.pages import extract, render
from d2dv.reading.selection import cited_pages, evidence_triggers, unreadable
from d2dv.reading.stage import Reading

ROOT = Path(__file__).resolve().parents[1]
KITS = ROOT / "tests/kits"
PDF = KITS / "2_study_FICTITIOUS_FICTA-001_partly_scanned.pdf"
OUT = KITS / "2_d2d_output_FICTITIOUS_one_line.json"


def make_batch(tmp: Path) -> Path:
    pdf = tmp / "fixture.pdf"
    pdf.write_bytes(PDF.read_bytes())
    output = tmp / "fixture_output.json"
    output.write_bytes(OUT.read_bytes())
    folder = create_batch([UploadSource([pdf, output])], KITS / "fish_schema.json", batches=tmp / "batches")
    approve_batch(folder.name, True, batches=folder.parent)
    return folder


def reply(text: str, finish: str = "stop") -> httpx.Response:
    return httpx.Response(200, json={
        "choices": [{"message": {"content": text}, "finish_reason": finish}],
        "usage": {"prompt_tokens": 9, "completion_tokens": 4, "cost": "0.02"},
    })


def read(folder: Path) -> Reading:
    return Reading.model_validate_json((folder / "work/STY0001/read_pdf.json").read_bytes())


async def test_cut_response_payload_and_shared_cache(
    tmp_path: Path, respx_mock: respx.MockRouter, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PORTKEY_API_KEY", "test-only")
    settings = load_settings(ROOT / "config/settings.yaml")
    first = make_batch(tmp_path)
    route = respx_mock.post(str(settings.portkey.base_url) + "/chat/completions").mock(side_effect=[
        reply("=== PAGE 5 ===\nMock transcription five\n=== PAGE 6 ===\nPartial six", "length"),
        reply('{"pages":[{"page":6,"text":"Mock transcription six"}]}'),
    ])
    status = await run_batch(first, settings, stages=STAGES[:1])
    assert status.counts == {"completed": 1} and status.cost_usd == Decimal("0.04")
    result = read(first)
    assert result.page_count == 6 and result.scanned_pages == result.ocr_pages == [5, 6]
    assert result.uncertain_pages == [] and result.status == "done"
    assert result.pages[4].source == "ocr" and result.pages[5].text == MARK + "Mock transcription six"
    assert result.usage.prompt_tokens == 18 and result.usage.completion_tokens == 8
    assert result.usage.cost_usd == Decimal("0.04")
    for call, numbers in zip(route.calls, [[5, 6], [6]], strict=True):
        body = json.loads(call.request.content)
        assert body["model"] == settings.models.ocr
        system, user = body["messages"]
        assert system["role"] == "system" and "=== PAGE" in system["content"]
        parts = user["content"]
        assert len(parts) == 2 * len(numbers)
        for i, n in enumerate(numbers):
            assert parts[i*2]["text"] == f"PDF page {n} of 6"
            url = parts[i*2+1]["image_url"]["url"]
            assert url.startswith("data:image/png;base64,")
            assert base64.b64decode(url.split(",", 1)[1])[:8] == b"\x89PNG\r\n\x1a\n"
    second = make_batch(tmp_path)
    await run_batch(second, settings, stages=STAGES[:1])
    cached = read(second)
    assert cached.cache_hits == 2 and cached.usage.calls == 0 and cached.usage.cost_usd == 0
    assert route.call_count == 2 and cached.pages == result.pages
    assert (second / "work/STY0001/pages.json").read_bytes() == (second / "work/STY0001/read_pdf.json").read_bytes()


async def test_missing_page_remains_uncertain_until_retry(
    tmp_path: Path, respx_mock: respx.MockRouter, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PORTKEY_API_KEY", "test-only")
    settings = load_settings(ROOT / "config/settings.yaml")
    folder = make_batch(tmp_path)
    route = respx_mock.post(str(settings.portkey.base_url) + "/chat/completions").mock(side_effect=[
        reply("=== PAGE 5 ===\nfive"), reply("=== PAGE 6 ===\npartial", "length"), reply("=== PAGE 6 ===\nsix"),
    ])
    await run_batch(folder, settings, stages=STAGES[:1])
    assert read(folder).uncertain_pages == [6] and read(folder).pages[5].source == "text"
    await run_batch(folder, settings, stages=STAGES[:1])
    assert read(folder).cache_hits == 1 and read(folder).uncertain_pages == []
    assert route.call_count == 3


def test_selection_and_numeric_boundaries() -> None:
    assert cited_pages("42 of 60; 12–14; 3, 5 and 7", 50) == {42, 12, 13, 14, 3, 5, 7}
    assert cited_pages(["2/30", "9 to 12"], 10) == {2, 9, 10}
    data = {"value": "4,8 µg/L", "pdf_page": "1", "quote": "test | unit"}
    assert evidence_triggers(["test unit 4.8 ug / L"], data) == [set()]
    assert evidence_triggers(["Table 1 2 3 4 5 6 7 8 14.8 ug/L"], data) == [
        {"quote_not_in_text", "value_not_in_text", "scrambled_table"}]
    assert unreadable("(cid:12)" * 20) and unreadable("longword" * 50)
    assert unreadable("a " * 60) and unreadable("bcdfg " * 28)
    assert not unreadable("Healthy text is readable. " * 15)
    assert transcriptions("=== PAGE 7 ===\nx", [5], False) == {}
    assert transcriptions("=== PAGE 5 ===\n[illegible]", [5], False) == {}


@pytest.mark.parametrize(("rotation", "text_rotation"), [(90, 0), (0, 90), (90, 90), (180, 0)])
def test_render_rotated_pages(rotation: int, text_rotation: int) -> None:
    with pymupdf.open() as doc:
        page = doc.new_page(width=300, height=400)
        page.insert_text((160, 240), "FICTITIOUS upright letters", rotate=text_rotation)
        page.set_rotation(rotation)
        extracted, = extract(doc, {}, load_settings(ROOT / "config/settings.yaml").ocr)
        assert extracted.rotation_correction == (text_rotation - rotation) % 360
        pix = pymupdf.Pixmap(render(doc, extracted, 72))
        # Verify the ink in the PNG runs horizontally, independent of metadata.
        ink = [(x, y) for y in range(pix.height) for x in range(pix.width) if pix.pixel(x, y)[0] < 128]
        xs, ys = zip(*ink)
        assert max(xs) - min(xs) > 5 * (max(ys) - min(ys))


def test_reference_page_selection_parity() -> None:
    # Compare the legacy triggers on their common contract, independently of new triggers.
    sample = ["Ordinary healthy words on a fictitious page. " * 4, "", "(cid:14)" * 40]
    data = {"pdf_page": "1 of 3", "exact_evidence": "an absent quote"}
    js = """
const fs = require('node:fs');
const code = fs.readFileSync('reference/n8n_code/s1_find_pages.js','utf8');
const input = JSON.parse(fs.readFileSync(0,'utf8'));
const AsyncFunction = Object.getPrototypeOf(async function(){}).constructor;
new AsyncFunction('$input',code)({first:()=>({json:input})})
.then(rows=>process.stdout.write(JSON.stringify(rows[0].json.read_reasons)));
"""
    run = subprocess.run(["node", "-e", js], input=json.dumps({"text": sample, "d2d": data}),
                         cwd=ROOT, text=True, capture_output=True, check=True)
    actual = evidence_triggers(sample, data)
    for text, reasons in zip(sample, actual):
        if sum(c.isalnum() for c in text) < 60:
            reasons.add("scanned")
        if unreadable(text):
            reasons.add("unreadable_text")
    assert {str(i): sorted(r)[0] for i, r in enumerate(actual, 1)} == json.loads(run.stdout)


def test_scanner_layer_and_append_merge(tmp_path: Path) -> None:
    from d2dv.reading.ocr import OCRReader

    settings = load_settings(ROOT / "config/settings.yaml")
    with pymupdf.open() as doc:
        page = doc.new_page(width=320, height=400)
        pixmap = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 100, 100), False)
        pixmap.clear_with(255)
        page.insert_image(page.rect, stream=pixmap.tobytes("png"), keep_proportion=False)
        page.insert_textbox(page.rect, "A readable synthetic text layer for an OCR scanner. " * 3)
        row, = extract(doc, {}, settings.ocr)
        assert row.triggers == ["large_image", "scanner_text_layer"]
        layer = row.text
        def unused_gateway() -> None:
            raise AssertionError("Cache merge must be local")
        reader = OCRReader(doc, unused_gateway, tmp_path, "fixture", settings.models.ocr, 200)
        reader.merge(row, "Mock image text", cache=True)
        assert row.source == "both" and row.text == layer.rstrip() + "\n\n" + MARK + "Mock image text"
        other = OCRReader(doc, unused_gateway, tmp_path, "fixture", settings.models.ocr, 300)
        assert other.cached(row) is None


@pytest.mark.parametrize("kit", ["acute", "fish", "sispa", "generic"])
def test_native_page_text_matches_audited_kits(kit: str) -> None:
    golden = json.loads((ROOT / "tests/golden" / f"{kit}_stage1.json").read_bytes())
    with pymupdf.open(KITS / "study_FICTITIOUS_FICTA-001.pdf") as pdf:
        pages = extract(pdf, golden["d2d"], load_settings(ROOT / "config/settings.yaml").ocr)
    assert [" ".join(p.text.split()) for p in pages] == [" ".join(t.split()) for t in golden["pages"]]
