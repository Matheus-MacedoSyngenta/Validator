"""Local n8n comparison and human-labelled gold-set evaluation."""
import json
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path
from typing import Literal

from openpyxl import load_workbook
from pydantic import BaseModel, Field, ValidationError

from d2dv.engine.store import approved_inputs
from d2dv.ingest.batch import ApprovalError
from d2dv.rules.schema import empty
from .aggregate import OUTCOMES, SECTIONS, Row, canonical, catalogue
from .reviews import snapshot

LEGACY = {"confirmed_correct": "correct", "confirmed_defect": "defect",
          "needs_human_review": "review", "not_applicable": "not_applicable"}


def fields(path: Path) -> dict[str, Row]:
    report = json.loads(path.read_text(encoding="utf-8-sig"))
    if isinstance(report, list) and len(report) == 1:
        report = report[0]
    if isinstance(report, dict) and "json" in report and "field_by_field" not in report:
        report = report["json"]
    if not isinstance(report, dict) or not isinstance(report.get("field_by_field"), list):
        raise ApprovalError("Expected one study report with a field_by_field array.")
    details = {}
    for section in SECTIONS:
        entries = report.get(section, [])
        if not isinstance(entries, list):
            raise ApprovalError("Expected an array of field details in the study report.")
        for entry in entries:
            if not isinstance(entry, dict) or not isinstance(entry.get("field_path"), str):
                raise ApprovalError("A study report detail is missing its field path.")
            details[entry["field_path"]] = entry
    result = {}
    for field in report["field_by_field"]:
        if not isinstance(field, dict) or not isinstance(field.get("field_path"), str) or not field["field_path"]:
            raise ApprovalError("A study report entry is missing its field path.")
        key = field["field_path"]
        if key in result:
            raise ApprovalError("Report contains a duplicate field path.")
        row = {**field, **details.get(key, {})}
        outcome = row.get("outcome") or LEGACY.get(row.get("final_result"))
        if outcome not in OUTCOMES:
            raise ApprovalError("Report contains an unknown field outcome.")
        reason = next((row[k] for k in ("decision_basis", "basis", "reason", "explanation") if row.get(k)), None)
        result[key] = dict(result=outcome, reason=reason, d2d_value=row.get("d2d_value"))
    return result


def compare_n8n(old_path: Path, new_path: Path) -> Row:
    def verdict(item: Row | None) -> Row:
        if item is None:
            return dict(result="absent", reason="Field is absent from the report.")
        return dict(result=item["result"], reason=item["reason"])

    old, new = fields(old_path), fields(new_path)
    rows = []
    for path in sorted(old.keys() | new.keys()):
        left, right = old.get(path), new.get(path)
        match = left is not None and right is not None and left["result"] == right["result"]
        rows.append(dict(field_path=path, comparison="same" if match else "different",
                         n8n=verdict(left), new=verdict(right)))
    same = sum(r["comparison"] == "same" for r in rows)
    return dict(same=same, different=len(rows)-same, fields=rows)


class Label(BaseModel):
    study: str = Field(pattern=r"^STY\d{4}$")
    field: str = Field(min_length=1)
    truth: Literal["correct", "incorrect", "not in pdf"]


def read_labels(path: Path) -> list[Label]:
    book = load_workbook(path, read_only=True)
    try:
        rows = book.active.values
        header = [str(v).strip().casefold().replace("_", " ") for v in next(rows, ())]
        columns = ("study code", "field path", "human truth")
        if any(header.count(c) != 1 for c in columns):
            raise ApprovalError("Expected workbook headers: study code, field path, human truth.")
        positions = [header.index(c) for c in columns]
        labels = []
        seen = set()
        for line, row in enumerate(rows, 2):
            if all(v is None for v in row):
                continue
            study, field, truth = [str(row[i]).strip() if row[i] is not None else "" for i in positions]
            try:
                label = Label(study=study.upper(), field=field, truth=truth.casefold())
            except ValidationError:
                raise ApprovalError(f"Invalid gold label on worksheet row {line}.") from None
            if (label.study, field) in seen:
                raise ApprovalError(f"Duplicate gold label on worksheet row {line}.")
            seen.add((label.study, field))
            labels.append(label)
        if not labels:
            raise ApprovalError("The gold workbook has no labels.")
        return labels
    finally:
        book.close()


def import_gold(path: Path, root: Path) -> Row:
    labels = read_labels(path)
    root.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(root / "gold.sqlite")) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS labels(batch TEXT, study TEXT, field TEXT, truth TEXT, "
                   "PRIMARY KEY(batch,study,field))")
        db.execute("DELETE FROM labels WHERE batch='pending'")
        db.executemany("INSERT INTO labels VALUES('pending',?,?,?)",
                       [(label.study, label.field, label.truth) for label in labels])
    return dict(imported_fields=len(labels), studies=len({label.study for label in labels}))


def metrics(counts: Counter) -> Row:
    tp, fp, fn = (counts[k] for k in ("tp", "fp", "fn"))
    return dict(**{k: counts[k] for k in ("tp", "fp", "fn", "tn", "unmatched", "unscored")},
                precision_pct=100 * tp / (tp+fp) if tp+fp else None,
                recall_pct=100 * tp / (tp+fn) if tp+fn else None)


def field_category(row: Row, truth: str) -> str:
    value = row["d2d_value"]
    absent = empty(value) or isinstance(value, str) and value.strip().casefold() in {
        "not reported", "not applicable", "n/a"}
    error = truth == "incorrect" or truth == "not in pdf" and not absent
    if row["result"] == "defect":
        return "tp" if error else "fp"
    return "fn" if error else "tn"


def score_reports(reports: Path, labels: list[tuple[str, str, str]], completed: set[str]) -> Row:
    mapping = catalogue()
    groups: dict[str, Counter] = defaultdict(Counter)
    total: Counter = Counter()
    missing = []
    previous, report = "", {}
    for study, path, truth in labels:
        if study != previous:
            filename = reports / f"{study}_report.json"
            report = fields(filename) if study in completed and filename.is_file() else {}
            previous = study
        row = report.get(path)
        group = mapping.get(canonical(path), {}).get("group", "Uncatalogued")
        if row is None:
            total["unmatched"] += 1
            groups[group]["unmatched"] += 1
            missing.append(dict(study=study, field_path=path))
            # A missing prediction cannot catch a human-labelled error. For "not in pdf"
            # the extraction value is needed to determine whether there was an error.
            category = {"incorrect": "fn", "correct": "tn", "not in pdf": "unscored"}[truth]
        else:
            category = field_category(row, truth)
        total[category] += 1
        groups[group][category] += 1
    return dict(labelled_fields=len(labels), matched_fields=len(labels)-len(missing),
                scored_fields=len(labels)-total["unscored"], overall=metrics(total),
                by_group={g: metrics(c) for g, c in sorted(groups.items())}, unmatched_fields=missing)


def score_gold(batch: Path, n8n_reports: Path | None = None) -> Row:
    _, codes = approved_inputs(batch)
    gold_path = batch.parent / "gold.sqlite"
    if not gold_path.is_file():
        raise ApprovalError("Import a gold workbook before scoring.")
    with closing(sqlite3.connect(gold_path)) as gold, gold:
        gold.execute("BEGIN IMMEDIATE")
        pending = bool(gold.execute("SELECT 1 FROM labels WHERE batch='pending' LIMIT 1").fetchone())
        labels = gold.execute("SELECT study,field,truth FROM labels WHERE batch=? ORDER BY study,field",
                              ("pending" if pending else batch.name,)).fetchall()
        if not labels:
            raise ApprovalError("Import the workbook for this batch before scoring.")
        if {r[0] for r in labels} - set(codes):
            raise ApprovalError("Gold workbook contains study codes outside the approved batch.")
        with closing(sqlite3.connect((batch / "engine.sqlite").resolve().as_uri()+"?mode=ro", uri=True)) as db:
            db.execute("BEGIN")
            if db.execute("SELECT state FROM batches").fetchone()[0] != "completed":
                raise ApprovalError("Gold scoring requires a completed batch.")
            completed = {r[0] for r in db.execute("SELECT code FROM studies WHERE state='completed'")}
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='review_events'").fetchone():
                _, reviews = snapshot(batch, db)
            else:
                reviews = dict(validator_wrong=0, adjudicated=0, false_error_rate_pct=None)
        result = score_reports(batch / "reports", labels, completed)
        if n8n_reports is not None:
            if not n8n_reports.is_dir():
                raise ApprovalError("Expected a local directory of n8n study reports.")
            result["n8n"] = score_reports(n8n_reports, labels, set(codes))
        if pending:
            gold.execute("DELETE FROM labels WHERE batch=?", (batch.name,))
            gold.execute("UPDATE labels SET batch=? WHERE batch='pending'", (batch.name,))
        return dict(batch_id=batch.name, **result, review_marks=reviews)
