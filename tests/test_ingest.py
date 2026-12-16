"""Phase 1 ingestion and approval checks using only fictitious inputs."""

import csv
import itertools
import json
import shutil
import subprocess
import sys
from pathlib import Path
from zipfile import ZipFile

import pymupdf
import pytest

from d2dv.ingest.batch import ApprovalError, BatchRecord, approve_batch, create_batch, pairing_root, sha256
from d2dv.ingest.pairing import Evidence, Hints, best_assignment, candidates, normalize
from d2dv.engine.store import approved_inputs
from d2dv.ingest.sources import LocalFolderSource, UploadSource

KITS = Path(__file__).resolve().parent / "kits"
PDF = KITS / "study_FICTITIOUS_FICTA-001.pdf"
OUTPUT = KITS / "d2d_output_FICTITIOUS.json"
SCHEMA = KITS / "fish_schema.json"


def manifest(folder: Path) -> list[dict[str, str]]:
    with (folder / "manifest.csv").open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def test_messy_sources_and_approval(tmp_path: Path) -> None:
    source = tmp_path / "drop"
    source.mkdir()
    for origin, name in [(PDF, "alpha-study.pdf"), (PDF, "alpha-study - Copy (1).pdf"),
                         (OUTPUT, "ALPHA__study_output (1).txt"), (SCHEMA, "chosen.json")]:
        shutil.copyfile(origin, source / name)
    with pymupdf.open() as doc:
        doc.new_page()
        doc.save(source / "orphan.pdf")
    (source / "notes.xyz").write_bytes(b"fixture")
    (source / "bad.json").write_text("{", encoding="utf-8")
    (source / "nested").mkdir()
    (source / "nested" / "delta-output.json").write_text('{"value": 12}', encoding="utf-8")
    before = {p: (p.stat().st_mtime_ns, sha256(p)) for p in source.rglob("*") if p.is_file()}
    batches = tmp_path / "batches"
    folder = create_batch([LocalFolderSource(source)], source / "chosen.json", batches=batches)
    rows = manifest(folder)
    assert sorted(r["status"] for r in rows) == sorted(
        ["ready", "ready", "check", "unpaired", "unpaired", "duplicate", "unsupported"])
    pair, = [r for r in rows if r["kind"] == "pair"]
    assert (pair["code"], pair["output_code"], pair["confidence"]) == ("STY0001", "OPT0001", "high")
    assert pair["name_score"] == "100.0" and pair["content_check"] == "confirmed"
    assert sha256(folder / "input/STY0001.pdf") == sha256(PDF) == pair["pdf_sha256"]
    assert sha256(folder / "input/OPT0001.json") == sha256(OUTPUT) == pair["output_sha256"]
    assert {p: (p.stat().st_mtime_ns, sha256(p)) for p in before} == before
    record = BatchRecord.model_validate_json((folder / "batch.json").read_bytes())
    assert record.schema_name == "chosen.json" and record.schema_sha256 == sha256(SCHEMA)
    assert not (folder / "approval.json").exists()
    assert approve_batch(folder.name, batches=batches).approved_studies == ["STY0001"]
    assert approve_batch(folder.name, batches=batches) == approve_batch(folder.name, batches=batches)
    assert not list((folder / "work").iterdir())


def test_zip_image_exact_filename_and_medium(tmp_path: Path) -> None:
    with pymupdf.open(PDF) as doc:
        png = doc[0].get_pixmap().tobytes("png")
    archive = tmp_path / "files.zip"
    with ZipFile(archive, "w") as out:
        out.writestr("../external/a.png", png)
        out.writestr("form.txt", json.dumps({"source_file": "A.PNG"}))
        out.writestr("x/bravo-study.pdf", PDF.read_bytes())
        out.writestr("y/bravo-studyy-output.json", "{}")
    batches = tmp_path / "batches"
    folder = create_batch([UploadSource(archive)], SCHEMA, batches=batches)
    pairs = [r for r in manifest(folder) if r["kind"] == "pair"]
    assert [(r["confidence"], r["paired_by"]) for r in pairs] == [
        ("high", "source filename"), ("medium", "name")]
    with pymupdf.open(folder / "input/STY0001.pdf") as converted:
        assert converted.is_pdf and len(converted) == 1
    assert not (tmp_path / "external").exists()
    selection = approve_batch(folder.name, True, batches=batches)
    assert selection.approved_studies == ["STY0001", "STY0002"]


def test_unavailable_converter_and_bad_pdf(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def unavailable(source: Path, target: Path) -> None:
        raise FileNotFoundError
    monkeypatch.setattr("d2dv.ingest.conversion.convert_word", unavailable)
    word = tmp_path / "example.docx"
    word.write_bytes(b"dummy word file")
    pdf = tmp_path / "example.pdf"
    pdf.write_bytes(b"dummy pdf file")
    batches = tmp_path / "batches"
    batch = create_batch([UploadSource([word, pdf])], SCHEMA, batches=batches)
    assert {row["reason"] for row in manifest(batch) if row["status"] == "check"} == {
        "needs conversion", "unreadable PDF"}
    with pytest.raises(ValueError, match="No eligible"):
        approve_batch(batch.name, True, batches=batches)


def test_global_assignment() -> None:
    assert normalize("A--b_copy (1)_Output.txt") == "a b"
    assert normalize("Report 28.PDF_output.json") == normalize("report_28.pdf")
    def edge(weight: int) -> Evidence:
        return Evidence(0, "", "", "", weight)
    edges = [{0: edge(100), 1: edge(99)}, {0: edge(98)}]
    assert best_assignment(edges) == {0: 1, 1: 0}
    # Compare displacement chains against the optimal total for all small binary graphs.
    for mask in itertools.product((0, 1), repeat=6):
        graph = [{j: edge((i + 1) * (j + 2)) for j in range(2) if mask[2 * i + j]} for i in range(3)]
        matches = best_assignment(graph)
        actual = sum(graph[i][j].weight for i, j in matches.items())
        best = max(sum(graph[i][j].weight for i, j in enumerate(assignment) if j is not None)
                   for assignment in itertools.product(*[[None, *options] for options in graph])
                   if len({j for j in assignment if j is not None}) == sum(j is not None for j in assignment))
        assert actual == best


def test_cli_multiple_sources(tmp_path: Path) -> None:
    args = [sys.executable, "-m", "d2dv.cli", "batch"]
    result = subprocess.run([*args, "create", "--source", str(PDF), "--source", str(OUTPUT),
                             "--schema", str(SCHEMA), "--config", str(KITS.parents[1] / "config/settings.yaml")],
                            cwd=tmp_path, check=True, capture_output=True, text=True)
    folder, = (tmp_path / "batches").iterdir()
    assert folder.name in result.stdout
    assert not (folder / "approval.json").exists()
    result = subprocess.run([*args, "approve", folder.name], cwd=tmp_path, capture_output=True, text=True)
    assert result.returncode == 1
    subprocess.run([*args, "approve", folder.name, "--include-medium"], cwd=tmp_path, check=True)


def test_unique_names_and_conflicting_evidence() -> None:
    studies = [(["Report-28.pdf"], ""), (["B.pdf"], "")]
    empty = Hints(set(), set())
    edges = candidates(studies, [(["REPORT_28.pdf_output.json"], empty)])
    assert edges[0][0].method == "exact name" and edges[0][0].confidence == "high"
    ambiguous = candidates(studies, [(["Report-28.json"], empty), (["Report_28_output.txt"], empty)])
    assert all(option.confidence == "medium" for option in ambiguous[0].values())
    conflicting = candidates(studies, [(["report-28.json"], Hints({"b.pdf"}, set()))])
    assert best_assignment(conflicting) == {1: 0} and conflicting[0][0].confidence == "medium"


@pytest.mark.parametrize("legacy", [False, True])
def test_review_unpaired_output_and_repeat_approval(tmp_path: Path, legacy: bool) -> None:
    source = tmp_path / "extraction.txt"
    source.write_bytes(b'{"kit":2}')
    folder = create_batch([UploadSource([PDF, source])], SCHEMA, batches=tmp_path/"batches")
    initial = (folder / "manifest.csv").read_bytes()
    output_digest = sha256(source)
    if legacy:
        (folder / "input/files" / (output_digest+".json")).rename(folder / "input/files/000002.txt")
    args = dict(batches=folder.parent, assignments={"STY0001": output_digest})
    with pytest.raises(ApprovalError):
        approve_batch(folder.name, batches=folder.parent, assignments={"STY0001": "unknown"})
    approval = approve_batch(folder.name, **args)
    assert approved_inputs(folder)[1] == ["STY0001"]
    assert approve_batch(folder.name, **args) == approval
    reviewed = pairing_root(folder)
    assert (reviewed/"input/OPT0001.json").read_bytes() == source.read_bytes()
    pair, = [r for r in manifest(reviewed) if r["kind"] == "pair"]
    assert pair["paired_by"] == "manual selection" and pair["original_output_name"] == source.name
    assert (folder/"manifest.csv").read_bytes() == initial
    (reviewed/"manifest.csv").write_bytes(b"modified kit manifest")
    with pytest.raises(ApprovalError, match="reviewed file pairs"):
        approved_inputs(folder)
