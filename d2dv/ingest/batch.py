"""Create batch workspaces and persist the human approval gate."""

import csv
import hashlib
import json
import os
import re
import shutil
import subprocess
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal
from uuid import uuid4

import pymupdf
from pydantic import BaseModel, Field

from d2dv.engine.artifacts import staged_file

from .conversion import study_pdf
from .pairing import Hints, PairingKeys, best_assignment, candidates, collect_hints, normalize
from .sources import LocalFolderSource, Source, SourceReadError, UploadSource

STUDIES = {".pdf", ".png", ".tif", ".tiff", ".jpg", ".jpeg", ".doc", ".docx"}
OUTPUTS = {".json", ".txt"}


class ApprovalError(ValueError):
    """Safe, actionable message about a batch approval."""


def reject_nonfinite(value: str) -> None:
    raise ValueError("Non-finite JSON number")


class ManifestRow(BaseModel):
    code: str = ""
    output_code: str = ""
    kind: str
    original_pdf_name: str = ""
    original_pdf_path: str = ""
    pdf_sha256: str = ""
    original_output_name: str = ""
    original_output_path: str = ""
    output_sha256: str = ""
    original_name: str = ""
    original_path: str = ""
    sha256: str = ""
    paired_by: str = ""
    name_score: float | None = None
    content_check: str = ""
    confidence: Literal["none", "medium", "high"] = "none"
    status: Literal["ready", "check", "unpaired", "unsupported", "duplicate"]
    reason: str = ""


class BatchRecord(BaseModel):
    batch_id: str
    schema_name: str
    schema_sha256: str
    schema_copy: str
    manifest_sha256: str


class Approval(BaseModel):
    batch_id: str
    approved_at: datetime
    manifest_sha256: str
    approved_studies: list[str]
    include_medium: bool
    excluded_studies: list[str] = []
    reviewed_manifest_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


@dataclass
class Item:
    name: str
    location: str
    digest: str
    copy: Path

    def row(self, kind: str, status: str, reason: str = "") -> ManifestRow:
        return ManifestRow(kind=kind, status=status, reason=reason, original_name=self.name,
                           original_path=self.location, sha256=self.digest)


def sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def source_for(path: Path, batches: Path) -> Source:
    if path.is_dir():
        return LocalFolderSource(path, exclude=batches)
    return UploadSource(path)


def unique_files(sources: Iterable[Source], folder: Path, schema: Item, rows: list[ManifestRow], *, preserve_order: bool = False
                 ) -> list[tuple[Item, list[str]]]:
    groups: dict[str, list[Item]] = defaultdict(list)
    serial = 0
    for source in sources:
        for entry in source.files():
            if entry.location == schema.location:
                continue
            serial += 1
            suffix = Path(entry.name).suffix.lower()
            # A source filename is never used as a local path.
            suffix = suffix if suffix in STUDIES | OUTPUTS else ".bin"
            path = folder / f"{serial:06}{suffix}"
            with path.open("xb") as out:
                shutil.copyfileobj(entry.stream, out)
            if entry.expected_size is not None and path.stat().st_size != entry.expected_size:
                raise SourceReadError("The file changed or its download was incomplete. Retry the import.")
            digest = sha256(path)
            item = Item(entry.name, entry.location, digest, path)
            if digest == schema.digest:
                rows.append(item.row("schema", "duplicate", schema.location))
                path.unlink()
            else:
                groups[digest].append(item)
    result = []
    for group in groups.values():
        if not preserve_order:
            group.sort(key=lambda item: (item.copy.suffix == ".bin", len(item.name), item.location.casefold()))
        primary, *duplicates = group
        for item in duplicates:
            rows.append(item.row("file", "duplicate", primary.location))
            item.copy.unlink()
        result.append((primary, [item.name for item in group]))
    return result


def build_manifest(groups: list[tuple[Item, list[str]]], folder: Path, rows: list[ManifestRow],
                   keys: PairingKeys, declared: dict[str, str] | None = None,
                   upload_order: dict[str, str | None] | None = None) -> None:
    studies: list[tuple[Item, list[str], Path, str]] = []
    outputs: list[tuple[Item, list[str], Hints]] = []
    for item, aliases in groups:
        suffix = item.copy.suffix
        if suffix in STUDIES:
            try:
                pdf, text = study_pdf(item.copy)
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, pymupdf.mupdf.FzErrorBase):
                reason = "unreadable PDF" if suffix == ".pdf" else "needs conversion"
                rows.append(item.row("study", "check", reason))
                continue
            studies.append((item, aliases, pdf, text))
        elif suffix in OUTPUTS:
            try:
                data = json.loads(item.copy.read_bytes(), parse_constant=reject_nonfinite)
            except (ValueError, UnicodeError, RecursionError):
                rows.append(item.row("output", "check", "invalid JSON"))
                continue
            if isinstance(data, dict) and ("$schema" in data and "properties" in data or
                                           "properties" in data and data.get("type") == "object"):
                rows.append(item.row("schema", "check", "additional schema"))
                continue
            outputs.append((item, aliases, collect_hints(data, keys)))
        else:
            rows.append(item.row("file", "unsupported", "unsupported format"))

    if upload_order is None:
        studies.sort(key=lambda s: (normalize(s[0].name), s[0].location.casefold()))
        outputs.sort(key=lambda o: (normalize(o[0].name), o[0].location.casefold()))
    else:
        position = {path: i for i, path in enumerate(upload_order)}
        studies.sort(key=lambda s: position[s[0].location])
    output_indices = {entry[0].location: i for i, entry in enumerate(outputs)}
    if declared is None:
        edges = candidates([(s[1], s[3]) for s in studies], [(o[1], o[2]) for o in outputs])
        if upload_order is None:
            matched = best_assignment(edges)
        else:
            matched = {i: output_indices[path] for i, (study, *_) in enumerate(studies)
                       if (path := upload_order[study.location]) in output_indices}
    else:
        if (set(declared) != {entry[0].location for entry in studies}
                or set(declared.values()) != set(output_indices) or len(declared) != len(outputs)):
            raise ValueError("Declared pairs must have distinct readable studies and valid outputs.")
        matched = {i: output_indices[declared[study.location]] for i, (study, *_) in enumerate(studies)}
        edges = []
    assigned = set(matched.values())
    competing: dict[tuple[int, int], int] = defaultdict(int)
    for options in edges:
        for output, evidence in options.items():
            competing[output, evidence.weight] += 1
    for index, (study, _, pdf, _) in enumerate(studies):
        code = f"STY{index + 1:04}"
        pdf.rename(folder / f"{code}.pdf")
        row = ManifestRow(code=code, kind="study", status="unpaired", original_pdf_name=study.name,
                          original_pdf_path=study.location, pdf_sha256=study.digest)
        if index in matched:
            output = matched[index]
            item = outputs[output][0]
            row.output_code = f"OPT{index + 1:04}"
            item.copy.rename(folder / f"{row.output_code}.json")
            row.original_output_name, row.original_output_path, row.output_sha256 = item.name, item.location, item.digest
            row.kind = "pair"
            if declared is not None:
                row.paired_by, row.confidence = "producer manifest", "high"
            elif output not in edges[index]:
                row.paired_by, row.confidence = "upload order", "medium"
            else:
                evidence = edges[index][output]
                row.paired_by, row.name_score = evidence.method, round(evidence.score, 2)
                row.content_check, row.confidence = evidence.content, evidence.confidence
                if (competing[output, evidence.weight] > 1 or
                        sum(other.weight == evidence.weight for other in edges[index].values()) > 1):
                    row.confidence, row.reason = "medium", "ambiguous match"
            row.status = "ready" if row.confidence == "high" else "check"
        rows.append(row)
    for index, (item, _, _) in enumerate(outputs):
        if index not in assigned:
            item.copy.rename(folder / "files" / (item.digest + ".json"))
            rows.append(ManifestRow(kind="output", status="unpaired", original_output_name=item.name,
                                    original_output_path=item.location, output_sha256=item.digest))


def create_batch(sources: Iterable[Source], schema: Path, *, batches: Path = Path("batches"),
                 keys: PairingKeys = PairingKeys(), declared: dict[str, str] | None = None,
                 upload_order: dict[str, str | None] | None = None) -> Path:
    batches.mkdir(parents=True, exist_ok=True)
    batch_id = uuid4().hex
    destination = batches / batch_id
    with TemporaryDirectory(dir=batches) as staging:
        workspace = Path(staging) / batch_id
        folder = workspace / "input"
        raw = folder / "files"
        raw.mkdir(parents=True)
        for name in ("work", "reports", "exports"):
            (workspace / name).mkdir()
        schema_copy = folder / ("schema" + schema.suffix.lower())
        shutil.copyfile(schema, schema_copy)
        schema_item = Item(schema.name, str(schema.resolve()), sha256(schema_copy), schema_copy)
        rows = [schema_item.row("schema", "ready")]
        groups = unique_files(sources, raw, schema_item, rows, preserve_order=upload_order is not None)
        build_manifest(groups, folder, rows, keys, declared, upload_order)
        manifest = workspace / "manifest.csv"
        write_manifest(manifest, rows)
        record = BatchRecord(batch_id=batch_id, schema_name=schema.name, schema_sha256=schema_item.digest,
                             schema_copy=schema_copy.relative_to(workspace).as_posix(), manifest_sha256=sha256(manifest))
        (workspace / "batch.json").write_text(record.model_dump_json(indent=2), encoding="utf-8")
        workspace.rename(destination)
    return destination


def write_manifest(path: Path, rows: list[ManifestRow]) -> None:
    with path.open("w", newline="", encoding="utf-8-sig") as out:
        writer = csv.DictWriter(out, fieldnames=list(ManifestRow.model_fields))
        writer.writeheader()
        writer.writerows(row.model_dump() for row in rows)


def pairing_root(folder: Path, approval: Approval | None = None) -> Path:
    """Resolve the immutable manifest and OPT copies selected by the first successful approval."""
    revisions = folder / "pairings"
    if not revisions.is_dir():
        return folder
    if approval is None and (folder / "approval.json").is_file():
        approval = Approval.model_validate_json((folder / "approval.json").read_bytes())
    if approval and approval.reviewed_manifest_sha256:
        return revisions / approval.reviewed_manifest_sha256
    return folder


def reviewed_pairs(folder: Path, rows: list[ManifestRow], assignments: dict[str, str],
                   staging: Path) -> tuple[list[ManifestRow], str | None]:
    studies = {r.code: r for r in rows if r.code and r.kind in {"study", "pair"}}
    outputs = {r.output_sha256: r for r in rows if r.output_sha256 and r.kind in {"output", "pair"}}
    used = set(assignments.values())
    if assignments.keys() - studies.keys() or used - outputs.keys() or len(used) != len(assignments):
        raise ApprovalError("Each output can be assigned to one study in this manifest.")
    if assignments == {code: r.output_sha256 for code, r in studies.items() if r.kind == "pair"}:
        return rows, None
    inputs = staging / "input"
    inputs.mkdir()
    updated = [r for r in rows if r.code not in studies and r.output_sha256 not in outputs]
    legacy_files: dict[str, Path] | None = None
    for code, study in studies.items():
        row = ManifestRow(kind="study", code=code, status="unpaired", original_pdf_name=study.original_pdf_name,
                          original_pdf_path=study.original_pdf_path, pdf_sha256=study.pdf_sha256)
        if code in assignments:
            digest = assignments[code]
            output = outputs[digest]
            if study.output_sha256 == digest:
                row = study
            else:
                row.kind, row.status, row.confidence, row.paired_by = "pair", "ready", "high", "manual selection"
                row.output_code, row.output_sha256 = "OPT" + code[3:], digest
                row.original_output_name, row.original_output_path = output.original_output_name, output.original_output_path
            source = (folder / "input" / (output.output_code + ".json") if output.output_code else
                      folder / "input/files" / (digest + ".json"))
            if not source.exists() and not output.output_code:
                # Older unpaired outputs were kept under sequential names in the intake directory.
                if legacy_files is None:
                    legacy_files = {sha256(p): p for p in (folder / "input/files").iterdir() if p.suffix in OUTPUTS}
                source = legacy_files.get(digest, source)
            if not source.is_file() or sha256(source) != digest:
                raise ApprovalError("An output copy has changed. Recreate the batch before approval.")
            os.link(source, inputs / (row.output_code + ".json"))
        updated.append(row)
    for digest, r in outputs.items():
        if digest not in used:
            updated.append(ManifestRow(kind="output", status="unpaired", output_sha256=digest,
                                       original_output_name=r.original_output_name, original_output_path=r.original_output_path))
    write_manifest(staging / "manifest.csv", updated)
    return updated, sha256(staging / "manifest.csv")


def approve_batch(batch_id: str, include_medium: bool = False, *, batches: Path = Path("batches"),
                  exclude: tuple[str, ...] = (), assignments: dict[str, str] | None = None) -> Approval:
    if not re.fullmatch(r"[a-f0-9]{32}", batch_id):
        raise ApprovalError("Invalid batch ID")
    folder = batches / batch_id
    record = BatchRecord.model_validate_json((folder / "batch.json").read_bytes())
    manifest = folder / "manifest.csv"
    if sha256(manifest) != record.manifest_sha256:
        raise ApprovalError("Manifest changed. Recreate the batch before approval.")
    with manifest.open(encoding="utf-8-sig", newline="") as source:
        rows = [ManifestRow.model_validate({**r, "name_score": r.get("name_score") or None}) for r in csv.DictReader(source)]
    with TemporaryDirectory(dir=folder) as temp:
        staging = Path(temp) / "reviewed"
        revision = None
        if assignments is not None:
            staging.mkdir()
            rows, revision = reviewed_pairs(folder, rows, assignments, staging)
        codes = [r.code for r in rows if r.kind == "pair" and
                 (r.status == "ready" or include_medium and r.confidence == "medium")]
        excluded = set(exclude)
        if excluded - set(codes):
            raise ApprovalError("Only eligible pairs can be excluded.")
        codes = [c for c in codes if c not in excluded]
        if not codes:
            raise ApprovalError("No eligible study pairs for approval.")
        approval = Approval(batch_id=batch_id, approved_at=datetime.now(timezone.utc),
                            manifest_sha256=record.manifest_sha256, approved_studies=codes, include_medium=include_medium,
                            excluded_studies=sorted(excluded), reviewed_manifest_sha256=revision)
        target = folder / "approval.json"
        published = False
        if revision and not target.exists():
            destination = folder / "pairings" / revision
            destination.parent.mkdir(exist_ok=True)
            try:
                staging.rename(destination)
                published = True
            except OSError:
                if not target.exists() and not destination.is_dir():
                    raise
        with staged_file(target) as prepared:
            prepared.write_text(approval.model_dump_json(indent=2), encoding="utf-8")
            try:
                os.link(prepared, target)
            except FileExistsError:
                existing = Approval.model_validate_json(target.read_bytes())
                if existing.approved_studies != codes or existing.reviewed_manifest_sha256 != revision:
                    if published and existing.reviewed_manifest_sha256 != revision:
                        shutil.rmtree(destination, ignore_errors=True)
                    raise ApprovalError("Batch already approved with a different selection.") from None
                return existing
        return approval
