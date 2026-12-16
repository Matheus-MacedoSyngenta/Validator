"""Per-batch durable state. A separate SQLite lock protects the foreground runner."""

import csv
import re
import sqlite3
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from decimal import Decimal
from pathlib import Path

from pydantic import BaseModel

from d2dv.ingest.batch import Approval, ApprovalError, BatchRecord, pairing_root, sha256

MIGRATIONS = Path(__file__).with_name("migrations")
NANO = Decimal(1_000_000_000)


class RunnerBusy(ApprovalError):
    """Another process currently owns this batch runner."""


class Stopped(Exception):
    """The operator or budget has suspended new work."""


class BatchStatus(BaseModel):
    batch_id: str
    state: str
    counts: dict[str, int]
    completed_stages: int
    total_stages: int
    eta_seconds: float | None
    prompt_tokens: int
    completion_tokens: int
    cost_usd: Decimal
    unpriced_calls: int


def batch_path(batch_id: str, root: Path = Path("batches")) -> Path:
    if not re.fullmatch(r"[a-f0-9]{32}", batch_id):
        raise ApprovalError("Invalid batch ID")
    folder = root / batch_id
    if not (folder / "batch.json").is_file():
        raise ApprovalError("Batch not found.")
    return folder


def approved_inputs(folder: Path) -> tuple[BatchRecord, list[str]]:
    if not (folder / "approval.json").is_file():
        raise ApprovalError("Approve the manifest before running this batch.")
    record = BatchRecord.model_validate_json((folder / "batch.json").read_bytes())
    approval = Approval.model_validate_json((folder / "approval.json").read_bytes())
    manifest = folder / "manifest.csv"
    if (record.batch_id != folder.name or approval.batch_id != folder.name or
            sha256(manifest) != record.manifest_sha256 or approval.manifest_sha256 != record.manifest_sha256):
        raise ApprovalError("Approval does not match this manifest.")
    if approval.reviewed_manifest_sha256:
        manifest = pairing_root(folder, approval) / "manifest.csv"
        if not manifest.is_file() or sha256(manifest) != approval.reviewed_manifest_sha256:
            raise ApprovalError("Approval does not match the reviewed file pairs.")
    with manifest.open(encoding="utf-8-sig", newline="") as stream:
        codes = [row["code"] for row in csv.DictReader(stream) if row["kind"] == "pair" and
                 row["code"] not in approval.excluded_studies and
                 (row["status"] == "ready" or approval.include_medium and row["confidence"] == "medium")]
    if codes != approval.approved_studies or not codes or any(not re.fullmatch(r"STY\d{4}", c) for c in codes):
        raise ApprovalError("Approved studies do not match the manifest.")
    return record, codes


@contextmanager
def runner_lock(folder: Path) -> Iterator[None]:
    # SQLite releases the OS file lock even if the process is killed.
    with closing(sqlite3.connect(folder / "runner.lock.sqlite", timeout=0)) as lock:
        try:
            lock.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError as error:
            if error.sqlite_errorcode in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                raise RunnerBusy("This batch already has an active runner.") from None
            raise
        yield


class Store:
    def __init__(self, db: sqlite3.Connection, batch_id: str) -> None:
        self.db = db
        self.batch_id = batch_id

    @classmethod
    @contextmanager
    def open(cls, folder: Path, codes: list[str]) -> Iterator["Store"]:
        with closing(sqlite3.connect(folder / "engine.sqlite", timeout=10)) as db:
            db.row_factory = sqlite3.Row
            version = db.execute("PRAGMA user_version").fetchone()[0]
            for script in sorted(MIGRATIONS.glob("*.sql")):
                number = int(script.name.split("_")[0])
                if number > version:
                    db.executescript(f"BEGIN IMMEDIATE;\n{script.read_text(encoding='utf-8')}\n"
                                     f"PRAGMA user_version={number};\nCOMMIT;")
            with db:
                db.execute("INSERT OR IGNORE INTO batches(id) VALUES (?)", (folder.name,))
                db.executemany("INSERT OR IGNORE INTO studies(code) VALUES (?)", [(code,) for code in codes])
            yield cls(db, folder.name)

    @property
    def state(self) -> str:
        return self.db.execute("SELECT state FROM batches").fetchone()[0]

    def start(self, action: str, workers: int, cap: Decimal, retry: str | None) -> list[str]:
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            state = self.state
            if state == "cancelled":
                raise ApprovalError("Batch is cancelled.")
            if state in {"paused", "paused_budget"} and action != "resume":
                raise ApprovalError("Use batch resume to continue the paused batch.")
            if self.db.execute("SELECT cost_nusd FROM batches").fetchone()[0] >= cap * NANO:
                raise ApprovalError("Batch budget reached. Raise the configured cap before resuming.")
            if retry:
                row = self.db.execute("SELECT state FROM studies WHERE code=?", (retry,)).fetchone()
                if row is None or row[0] != "not_processed":
                    raise ApprovalError("Retry requires an approved study marked not_processed.")
            self.close_interrupted()
            self.db.execute("UPDATE batches SET state='running', workers=?", (workers,))
            if retry:
                codes = [retry]
            else:
                codes = [r[0] for r in self.db.execute("SELECT code FROM studies WHERE state!='not_processed' ORDER BY code")]
            self.db.executemany("UPDATE studies SET state='queued',error_type=NULL,error_message=NULL WHERE code=?",
                                [(code,) for code in codes])
        return codes

    def recover_idle_runner(self, folder: Path) -> None:
        if self.state != "running":
            return
        try:
            with runner_lock(folder):
                if self.state == "running":
                    with self.db:
                        self.close_interrupted()
                    self.stop("interrupted")
        except RunnerBusy:
            pass

    def close_interrupted(self) -> None:
        now = time.time()
        self.db.execute("UPDATE stage_runs SET state='interrupted',ended=?,duration=MAX(0,?-started) "
                        "WHERE state='running'", (now, now))

    def stop(self, state: str) -> None:
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            previous = self.state
            if previous in {"completed", "cancelled"} or (state == "interrupted" and previous != "running"):
                return
            self.db.execute("UPDATE batches SET state=?", (state,))
            self.db.execute("UPDATE studies SET state=? WHERE state IN "
                            "('running','queued','paused','paused_budget','interrupted')", (state,))

    def begin_stage(self, code: str, stage: str, input_hash: str) -> int:
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if self.state != "running":
                raise Stopped
            cur = self.db.execute("INSERT INTO stage_runs(code,stage,input_hash,state,started) "
                                  "VALUES(?,?,?,'running',?)", (code, stage, input_hash, time.time()))
            self.db.execute("UPDATE studies SET state='running',stage=? WHERE code=? "
                            "AND state IN ('queued','running')", (stage, code))
            return int(cur.lastrowid)

    def end_stage(self, run: int, state: str, digest: str | None = None) -> None:
        now = time.time()
        with self.db:
            self.db.execute("UPDATE stage_runs SET state=?,ended=?,duration=MAX(0,?-started),artifact_hash=? "
                            "WHERE id=?", (state, now, now, digest, run))

    def charge(self, run: int, prompt: int, completion: int, cost: Decimal | None, cap: Decimal) -> None:
        amount = int((cost * NANO).to_integral_value()) if cost is not None else 0
        with self.db:
            self.db.execute("UPDATE stage_runs SET prompt_tokens=prompt_tokens+?,completion_tokens=completion_tokens+?,"
                            "cost_nusd=cost_nusd+?,unpriced_calls=unpriced_calls+? WHERE id=?",
                            (prompt, completion, amount, int(cost is None), run))
            self.db.execute("UPDATE batches SET cost_nusd=cost_nusd+?", (amount,))
            total = self.db.execute("SELECT cost_nusd FROM batches").fetchone()[0]
            if total >= cap * NANO and self.state == "running":
                self.db.execute("UPDATE batches SET state='paused_budget'")
                self.db.execute("UPDATE studies SET state='paused_budget' WHERE state IN ('queued','running')")

    def status(self, stages: int) -> BatchStatus:
        counts = {r[0]: r[1] for r in self.db.execute("SELECT state,count(*) FROM studies GROUP BY state")}
        row = self.db.execute("SELECT coalesce(sum(prompt_tokens),0), coalesce(sum(completion_tokens),0), "
                              "coalesce(sum(unpriced_calls),0), avg(CASE WHEN state='done' THEN duration END) "
                              "FROM stage_runs").fetchone()
        done = self.db.execute("SELECT count(*) FROM stage_runs WHERE state='done' AND id IN "
                               "(SELECT max(id) FROM stage_runs GROUP BY code,stage)").fetchone()[0]
        total = stages * sum(counts.values()) + 1
        state, workers, cost = self.db.execute("SELECT state,workers,cost_nusd FROM batches").fetchone()
        eta = None
        if state == "completed":
            eta = 0
        elif state == "running" and row[3] is not None:
            eta = round(max(0, total - done) * row[3] / workers, 2)
        return BatchStatus(batch_id=self.batch_id, state=state, counts=counts, completed_stages=done,
                           total_stages=total, eta_seconds=eta, prompt_tokens=row[0], completion_tokens=row[1],
                           cost_usd=Decimal(cost) / NANO, unpriced_calls=row[2])
