"""Append-only human assessments tied to the exact study report that was reviewed."""
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints

from d2dv.ingest.batch import ApprovalError, sha256
from .aggregate import Row, report_rows

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=150)]
Action = Literal["Error confirmed", "Validator wrong", "Not sure", "Confirm", "Undo"]


class Mark(BaseModel):
    study: str = Field(pattern=r"^STY\d{4}$")
    field: str = Field(min_length=1)
    action: Action
    reviewer: Name
    role: Literal["reviewer", "specialist"]
    note: str = Field(default="", max_length=4000)
    revision: int = Field(ge=0)
    report_hash: str = Field(pattern=r"^[a-f0-9]{64}$")


def record_mark(batch: Path, db: sqlite3.Connection, mark: Mark) -> int:
    report = batch / "reports" / f"{mark.study}_report.json"
    if not report.is_file() or sha256(report) != mark.report_hash:
        raise ApprovalError("The report changed. Reload the field before reviewing.")
    row = next((r for r in report_rows(json.loads(report.read_bytes())) if r["field_path"] == mark.field), None)
    if not row or row["outcome"] not in ("defect", "review"):
        raise ApprovalError("Only fields marked defect or review can be assessed.")
    with db:
        db.execute("BEGIN IMMEDIATE")
        prior = db.execute("SELECT id,active_id FROM review_events WHERE study=? AND field=? AND report_hash=? "
                           "ORDER BY id DESC LIMIT 1", (mark.study, mark.field, mark.report_hash)).fetchone()
        if mark.revision != (prior[0] if prior else 0):
            raise ApprovalError("Another review was saved. Reload the field.")
        active = prior[1] if prior else None
        current = db.execute("SELECT status,previous_id FROM review_events WHERE id=?", (active,)).fetchone()
        status = mark.action
        if status == "Confirm":
            if mark.role != "specialist" or not current or current[0] != "Pending specialist":
                raise ApprovalError("A specialist must confirm a pending assessment.")
            status = "Validator wrong"
        elif status == "Validator wrong" and row["critical"] and mark.role != "specialist":
            status = "Pending specialist"
        elif status == "Undo" and not current:
            raise ApprovalError("There is no active assessment to undo.")
        entry = db.execute("INSERT INTO review_events(study,field,report_hash,action,status,reviewer,role,note,"
                           "created_at,previous_id) VALUES(?,?,?,?,?,?,?,?,?,?)",
                           (mark.study, mark.field, mark.report_hash, mark.action, status, mark.reviewer,
                            mark.role, mark.note, datetime.now(timezone.utc).isoformat(), active)).lastrowid
        db.execute("UPDATE review_events SET active_id=? WHERE id=?", (current[1] if status == "Undo" else entry, entry))
    return entry


def snapshot(batch: Path, db: sqlite3.Connection) -> tuple[dict[tuple[str, str], Row], Row]:
    rows = db.execute("SELECT e.study,e.field,e.report_hash,e.active_id,e.id,a.status,a.reviewer,a.role,a.note,"
                      "a.created_at FROM review_events e LEFT JOIN review_events a ON a.id=e.active_id WHERE e.id IN "
                      "(SELECT MAX(id) FROM review_events GROUP BY study,field,report_hash) "
                      "AND e.study IN (SELECT code FROM studies WHERE state='completed')").fetchall()
    marks = {}
    hashes = {}
    for study, field, checksum, active, revision, status, reviewer, role, note, created in rows:
        if study not in hashes:
            marker = batch / "work" / study / "study_outputs.json"
            hashes[study] = json.loads(marker.read_bytes()).get("report_sha256") if marker.exists() else None
        if hashes[study] == checksum:
            marks[study, field] = dict(revision=revision, mark=status, reviewer=reviewer, role=role,
                                       note=note, reviewed_at=created)
    wrong = sum(m["mark"] == "Validator wrong" for m in marks.values())
    decided = wrong + sum(m["mark"] == "Error confirmed" for m in marks.values())
    return marks, dict(validator_wrong=wrong, adjudicated=decided,
                       false_error_rate_pct=100*wrong/decided if decided else None)
