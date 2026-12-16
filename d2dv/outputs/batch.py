"""Build batch-level views from completed studies and the approved manifest."""
import csv
import json
import os
import sqlite3
import time
from collections import Counter, defaultdict
from collections.abc import Iterator
from contextlib import ExitStack, closing
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, RootModel, TypeAdapter

from d2dv.ai.selection import digest, resource
from d2dv.engine.artifacts import staged_file, write_json
from d2dv.ingest.batch import BatchRecord, pairing_root, sha256
from .aggregate import Bucket, Row, canonical, catalogue, example, report_rows, review_priorities
from .narrative import narrate
from .workbook import workbook
from .reviews import snapshot

if TYPE_CHECKING:
    from d2dv.engine.stages import StudyContext

PRIORITIES = ("critical_defect", "review", "human_sample")
ROW = TypeAdapter(Row)


class BatchFiles(BaseModel):
    stage: Literal["batch_outputs"] = "batch_outputs"
    scope: Literal["batch"] = "batch"
    input_hash: str
    status: Literal["done", "partial"]
    files: dict[str, str]


def run_metrics(db: sqlite3.Connection) -> Row:
    # Combine overlapping intervals so parallel studies do not multiply elapsed time.
    now = time.time()
    active = end = 0.0
    for started, ended in db.execute("SELECT started,COALESCE(ended,?) FROM stage_runs ORDER BY started", (now,)):
        active += max(0, ended-max(started, end))
        end = max(end, ended)
    prompt, completion, cost, unpriced = db.execute(
        "SELECT SUM(prompt_tokens),SUM(completion_tokens),SUM(cost_nusd),SUM(unpriced_calls) FROM stage_runs").fetchone()
    return dict(active_seconds=round(active, 3), prompt_tokens=prompt or 0, completion_tokens=completion or 0,
                cost_usd=str(Decimal(cost or 0) / 10**9), unpriced_calls=unpriced or 0)


def entries(spool: sqlite3.Connection, queue: bool = False, code: str | None = None) -> Iterator[Row]:
    if queue:
        rows = spool.execute("SELECT payload,priority FROM entries WHERE priority IS NOT NULL ORDER BY priority,rowid")
    elif code is not None:
        rows = spool.execute("SELECT payload,NULL FROM entries WHERE study=? AND defect=1 ORDER BY rowid", (code,))
    else:
        rows = spool.execute("SELECT payload,NULL FROM entries WHERE defect=1 ORDER BY rowid")
    for payload, rank in rows:
        item = json.loads(payload)
        if rank is not None:
            item["priority"] = PRIORITIES[rank]
        yield item


def detailed(path: Path, batch: str, studies: list[Row], spool: sqlite3.Connection, prompt_version: str) -> None:
    with path.open("wb") as stream:
        stream.write(b'{"batch_id":' + json.dumps(batch).encode() + b',"prompt_version":' +
                     json.dumps(prompt_version).encode() + b',"studies":[')
        for i, study in enumerate(studies):
            if i:
                stream.write(b",")
            stream.write(ROW.dump_json({**study, "defects": list(entries(spool, code=study["study"]))}))
        stream.write(b'],"review_queue":[')
        for i, item in enumerate(entries(spool, queue=True)):
            if i:
                stream.write(b",")
            stream.write(ROW.dump_json(item))
        stream.write(b"]}")


def collect(report: Row, code: str, mapping: dict[str, Row], fields: dict[str, Bucket],
            groups: dict[str, Bucket], spool: sqlite3.Connection, pct: float, seed: str) -> Row:
    rows = list(report_rows(report))
    picks = review_priorities(rows, pct, seed)
    study = Bucket()
    for row in rows:
        item = example(code, row)
        path = canonical(item["field"])
        group = mapping.get(path, {}).get("group", "Uncatalogued")
        fields[path].add(item, row)
        groups[group].add(item, row)
        study.add(item, row)
        priority = picks.get(item["field"])
        defect = item["outcome"] == "defect"
        if priority or defect:
            spool.execute("INSERT INTO entries VALUES(?,?,?,?)", (
                code, defect, PRIORITIES.index(priority) if priority else None, ROW.dump_json(item)))
    return study.summary()


class BatchOutputs:
    name = "batch_outputs"

    @property
    def version(self) -> str:
        return digest("batch-3", sha256(resource("config/fields.csv")), sha256(resource("prompts/narrative_system.md")))

    def reusable(self, path: Path) -> bool:
        try:
            saved = BatchFiles.model_validate_json(path.read_bytes())
            return saved.status == "done" and bool(saved.files) and all(
                sha256(path.parents[1] / name) == checksum for name, checksum in saved.files.items())
        except (OSError, ValueError):
            return False

    async def run(self, ctx: "StudyContext") -> Path:
        with closing(sqlite3.connect(ctx.batch / "engine.sqlite")) as engine, closing(sqlite3.connect("")) as spool:
            spool.execute("CREATE TABLE entries(study TEXT,defect INTEGER,priority INTEGER,payload BLOB)")
            spool.execute("CREATE INDEX per_study ON entries(study,defect)")
            spool.execute("CREATE INDEX per_priority ON entries(priority)")
            return await self.build(ctx, engine, spool)

    async def build(self, ctx: "StudyContext", engine: sqlite3.Connection, spool: sqlite3.Connection) -> Path:
        with (pairing_root(ctx.batch) / "manifest.csv").open(encoding="utf-8-sig", newline="") as source:
            manifest = list(csv.DictReader(source))
        states = {code: (state, error) for code, state, error in engine.execute(
            "SELECT code,state,error_message FROM studies")}
        ledger = {code: (str(Decimal(amount) / 10**9), unpriced) for code, amount, unpriced in engine.execute(
            "SELECT code,SUM(cost_nusd),SUM(unpriced_calls) FROM stage_runs GROUP BY code")}
        mapping = catalogue()
        fields: dict[str, Bucket] = defaultdict(Bucket)
        groups: dict[str, Bucket] = defaultdict(Bucket)
        studies = []
        counts: Counter[str] = Counter()
        partial = False
        options = ctx.settings.outputs
        prompt = resource("prompts/narrative_system.md").read_text(encoding="utf-8")
        version = prompt.splitlines()[0].lstrip("# ") + "-" + digest(prompt)[:12]
        seed = ctx.batch.name
        for m in manifest:
            if m["kind"] not in {"study", "pair"}:
                continue
            code = m["code"]
            state, error = states.get(code, ("not_processed", m["reason"] or "Study was not approved for processing."))
            study = dict(study=code, original_name=m["original_pdf_name"] or m["original_name"],
                         original_sha256=m["pdf_sha256"] or m["sha256"], decision="not_processed",
                         reason=error, report=None, narrative=None)
            study["cost_usd"], study["unpriced_calls"] = ledger.get(code, ("0", 0))
            if state == "completed":
                name = f"{code}_report.json"
                report = json.loads((ctx.batch / "reports" / name).read_bytes())
                if (report["batch_id"], report["study_code"]) != (ctx.batch.name, code):
                    raise ValueError("Study report does not match the batch")
                stats = collect(report, code, mapping, fields, groups, spool, options.human_sample_pct, seed+code)
                paragraph = await narrate(ctx, code, stats, prompt, version)
                partial |= paragraph.status == "unavailable"
                study.update({k: v for k, v in stats.items() if k not in ("studies", "examples", "top_reasons")},
                             decision=report["decision"], report=name, narrative=paragraph.model_dump())
                del report
            counts[study["decision"]] += 1
            studies.append(study)
        by_group = []
        for name, bucket in sorted(groups.items()):
            stats = bucket.summary()
            paragraph = None
            if stats["accuracy_pct"] is not None and stats["accuracy_pct"] < options.weak_group_pct:
                result = await narrate(ctx, name, stats, prompt, version)
                partial |= result.status == "unavailable"
                paragraph = result.model_dump()
            by_group.append(dict(group=name, **stats, narrative=paragraph))
        by_field = [dict(field=p, group=mapping.get(p, {}).get("group", "Uncatalogued"),
                         number=mapping.get(p, {}).get("number"), **b.summary()) for p, b in sorted(fields.items())]
        batch = BatchRecord.model_validate_json((ctx.batch / "batch.json").read_bytes())
        totals = {k: counts[k] for k in ("PASS", "REVIEW", "FAIL", "not_processed")}
        run = dict(batch_id=batch.batch_id, schema=batch.schema_name, schema_sha256=batch.schema_sha256,
                   prompt_version=version, model=ctx.settings.models.validator, sample_seed=seed,
                   **options.model_dump(), **totals, **run_metrics(engine))
        summary = dict(batch_id=batch.batch_id, run_info=run, totals=totals, by_group=by_group,
                       by_field=by_field, studies=studies)
        names = ["reports/batch_summary.json", "reports/batch_detailed.json", f"exports/BATCH_{ctx.batch.name}.xlsx"]
        with ExitStack() as stack:
            staged = [stack.enter_context(staged_file(ctx.batch / name)) for name in names]
            write_json(staged[0], RootModel[Row](summary))
            detailed(staged[1], batch.batch_id, studies, spool, version)
            marks, rates = snapshot(ctx.batch, engine)
            workbook(staged[2], summary, studies, entries(spool), entries(spool, queue=True), manifest, {**run, **rates}, marks)
            hashes = {name: sha256(path) for name, path in zip(names, staged, strict=True)}
            for name, path in zip(names, staged, strict=True):
                os.replace(path, ctx.batch / name)
        return write_json(ctx.artifact, BatchFiles(input_hash=ctx.input_hash, files=hashes,
                                                  status="partial" if partial else "done"))
