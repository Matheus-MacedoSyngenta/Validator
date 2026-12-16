"""Aggregate field outcomes across records and matched studies."""
import csv
import json
import math
import random
import re
import sqlite3
from contextlib import closing
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

from d2dv.ai.selection import resource
from d2dv.ingest.batch import pairing_root

OUTCOMES = ("correct", "defect", "review", "not_extracted", "not_applicable")
SECTIONS = ("confirmed_defects", "human_review_queue", "confirmed_correct_fields", "not_applicable_fields")
Row = dict[str, Any]


def canonical(path: str) -> str:
    return re.sub(r"\[[^\]]*\]", "[]", path)


def catalogue() -> dict[str, Row]:
    with resource("config/fields.csv").open(encoding="utf-8-sig", newline="") as source:
        return {row["path"]: row for row in csv.DictReader(source)}


def report_rows(report: Row) -> Iterator[Row]:
    details = {r["field_path"]: r for key in SECTIONS for r in report[key]}
    for field_row in report["field_by_field"]:
        yield {**field_row, **details[field_row["field_path"]]}


def accuracy(counts: Counter[str]) -> float | None:
    denominator = sum(counts[k] for k in ("correct", "review", "defect"))
    return 100 * counts["correct"] / denominator if denominator else None


def example(study: str, row: Row) -> Row:
    path = row["field_path"]
    reason = row.get("decision_basis") or row.get("reason") or row.get("explanation", "")
    return dict(study=study, field=path, record=path.rpartition(".")[0], outcome=row["outcome"],
                critical=row["critical"], reason=reason, explanation=row.get("explanation", ""),
                proof_type=row.get("proof_type"), d2d_value=row["d2d_value"], pdf_value=row.get("pdf_value"),
                page=row.get("pdf_page"), quote=row.get("pdf_quote"))


@dataclass
class Bucket:
    counts: Counter[str] = field(default_factory=Counter)
    reasons: Counter[str] = field(default_factory=Counter)
    studies: int = 0
    last_study: str = ""
    examples: list[Row] = field(default_factory=list)

    def add(self, item: Row, row: Row) -> None:
        study, outcome = item["study"], item["outcome"]
        if outcome not in OUTCOMES:
            raise ValueError("Unknown field outcome")
        if study != self.last_study:  # Reports are consumed one complete study at a time.
            self.studies += 1
            self.last_study = study
        self.counts[outcome] += 1
        if outcome in ("defect", "review"):
            reason = row.get("ai_status") if outcome == "defect" else None
            key = " ".join(str(reason or item["reason"]).casefold().split()).rstrip(".")
            self.reasons[key or outcome] += 1
        priority = {"defect": 0, "review": 1, "not_extracted": 2, "correct": 3, "not_applicable": 4}
        self.examples.append(item)
        self.examples.sort(key=lambda r: priority[r["outcome"]])
        del self.examples[3:]

    def summary(self) -> Row:
        return dict(studies=self.studies, values=sum(self.counts.values()),
                    **{k: self.counts[k] for k in OUTCOMES}, accuracy_pct=accuracy(self.counts),
                    top_reasons=[dict(reason=k, count=n) for k, n in self.reasons.most_common(3)],
                    examples=self.examples)


def review_priorities(rows: list[Row], pct: float, seed: str) -> dict[str, str]:
    picked = {}
    pool = []
    for row in rows:
        path = row["field_path"]
        if row["outcome"] == "defect" and row["critical"]:
            picked[path] = "critical_defect"
        elif row["outcome"] == "review":
            picked[path] = "review"
        elif row.get("human_sample"):
            picked[path] = "human_sample"
        else:
            pool.append(row)
    rng = random.Random(seed)
    size = math.ceil(len(pool) * pct / 100)
    sample = rng.sample(pool, size)
    # Reserve one spot for a correct field whenever the sample has room for one.
    if sample and not any(r["outcome"] == "correct" for r in sample):
        correct = [r for r in pool if r["outcome"] == "correct"]
        if correct:
            sample[-1] = rng.choice(correct)
    picked.update((r["field_path"], "human_sample") for r in sample)
    return picked


def compare(old: Path, new: Path) -> Row:
    def index(batch: Path) -> dict[str, str]:
        with closing(sqlite3.connect((batch / "engine.sqlite").resolve().as_uri() + "?mode=ro", uri=True)) as db:
            if db.execute("SELECT state FROM batches").fetchone()[0] != "completed":
                raise ValueError("Compare requires two completed batches")
            completed = {r[0] for r in db.execute("SELECT code FROM studies WHERE state='completed'")}
        with (pairing_root(batch) / "manifest.csv").open(encoding="utf-8-sig", newline="") as source:
            return {m["pdf_sha256"]: m["code"] for m in csv.DictReader(source)
                    if m["kind"] == "pair" and m["code"] in completed}

    before, after = index(old), index(new)
    matched = sorted(before.keys() & after.keys())
    def scores(batch: Path, codes: dict[str, str]) -> dict[str, Counter]:
        result: dict[str, Counter] = {}
        for sha in matched:
            code = codes[sha]
            if not re.fullmatch(r"STY\d{4}", code):
                raise ValueError("Invalid study code in summary")
            report = json.loads((batch / "reports" / f"{code}_report.json").read_bytes())
            for r in report["field_by_field"]:
                result.setdefault(canonical(r["field_path"]), Counter())[r["outcome"]] += 1
        return result

    a, b = scores(old, before), scores(new, after)
    fields = []
    for path in sorted(a.keys() | b.keys()):
        x, y = a.get(path, Counter()), b.get(path, Counter())
        left, right = accuracy(x), accuracy(y)
        fields.append(dict(field=path, before_pct=left, after_pct=right,
                           before_values=sum(x.values()), after_values=sum(y.values()),
                           change_pp=right-left if left is not None and right is not None else None))
    return dict(old_batch=old.name, new_batch=new.name, matched_studies=len(matched),
                unmatched_old=len(before)-len(matched), unmatched_new=len(after)-len(matched), fields=fields)
