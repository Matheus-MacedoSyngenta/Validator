"""Refresh the batch workbook after a human assessment, without invoking the gateway."""
import csv
import json
import os
import sqlite3
from collections import defaultdict
from contextlib import closing
from pathlib import Path

from pydantic import RootModel

from d2dv.engine.artifacts import staged_file, write_json
from d2dv.ingest.batch import pairing_root, sha256
from d2dv.outputs.aggregate import Bucket, catalogue
from d2dv.outputs.batch import BatchFiles, collect, entries
from d2dv.outputs.reviews import snapshot
from d2dv.outputs.workbook import workbook


def refresh_excel(folder: Path, db: sqlite3.Connection) -> None:
    summary = json.loads((folder / "reports/batch_summary.json").read_bytes())
    run = summary["run_info"]
    marks, rates = snapshot(folder, db)
    with (pairing_root(folder) / "manifest.csv").open(encoding="utf-8-sig", newline="") as stream:
        manifest = list(csv.DictReader(stream))
    name = f"exports/BATCH_{folder.name}.xlsx"
    with staged_file(folder / name) as staged, closing(sqlite3.connect("")) as spool:
        spool.execute("CREATE TABLE entries(study TEXT,defect INTEGER,priority INTEGER,payload BLOB)")
        mapping = catalogue()
        for study in summary["studies"]:
            if study["report"]:
                code = study["study"]
                report = json.loads((folder / "reports" / f"{code}_report.json").read_bytes())
                collect(report, code, mapping, defaultdict(Bucket), defaultdict(Bucket), spool,
                        run["human_sample_pct"], run["sample_seed"] + code)
        workbook(staged, summary, summary["studies"], entries(spool), entries(spool, queue=True),
                 manifest, {**run, **rates}, marks)
        marker = folder / "work/batch_outputs.json"
        outputs = BatchFiles.model_validate_json(marker.read_bytes())
        outputs.files[name] = sha256(staged)
        os.replace(staged, folder / name)
        write_json(marker, outputs)
        revision = db.execute("SELECT MAX(id) FROM review_events").fetchone()[0] or 0
        write_json(folder / "work/review_export.json", RootModel[int](revision))
