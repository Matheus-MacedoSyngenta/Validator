"""Run approved studies with recoverable stage checkpoints."""

import asyncio
import hashlib
import json
import logging
from collections.abc import AsyncIterator, Sequence
from contextlib import ExitStack, asynccontextmanager
from contextvars import ContextVar
from decimal import Decimal
from pathlib import Path

from pydantic import ValidationError

from d2dv.ai.stage import AIStage
from d2dv.ai.selection import sample_batch
from d2dv.config.settings import Settings
from d2dv.reading.stage import PageSlots
from d2dv.ingest.batch import ApprovalError, pairing_root, sha256
from d2dv.portkey.client import ChatResult, PortkeyClient
from d2dv.portkey.limiter import ConcurrencyLimiter

from .stages import BATCH_OUTPUTS, STAGES, Stage, StageArtifact, StudyContext, StubStage, StudyOutputs
from .store import BatchStatus, RunnerBusy, Stopped, Store, approved_inputs, runner_lock

logger = logging.getLogger(__name__)


def fingerprint(*values: object) -> str:
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()


class Runtime:
    def __init__(self, store: Store, settings: Settings) -> None:
        self.store = store
        self.settings = settings
        limits = settings.parallel
        self.limiter = ConcurrencyLimiter(min(limits.ai_calls_per_study, limits.portkey_max))
        self.ocr_slots = PageSlots(limits.ocr_pages)
        self.successes = 0
        self.cap = Decimal(str(settings.budget.max_usd_per_batch))
        self.active_run: ContextVar[int] = ContextVar("active_stage_run")
        self.client: PortkeyClient | None = None

    def ready(self) -> None:
        if self.store.state != "running":
            raise Stopped

    def gateway(self) -> PortkeyClient:
        if self.client is None:
            self.client = PortkeyClient(self.settings, limiter=self.limiter, before_attempt=self.ready,
                                        on_attempt=self.observe)
        return self.client

    def observe(self, status: str, result: ChatResult | None) -> None:
        previous = self.limiter.limit
        current = previous
        if result is not None:
            usage = result.usage
            self.store.charge(self.active_run.get(), usage.prompt_tokens, usage.completion_tokens, result.cost, self.cap)
            self.successes += 1
            if self.successes >= self.settings.parallel.successes_before_increase:
                current = min(previous + 1, self.settings.parallel.portkey_max)
                self.successes = 0
        else:
            self.successes = 0
            if status in {"429", "timeout"}:
                current = max(1, previous // 2)
        if current != previous:
            self.limiter.resize(current)
            logger.info("batch=%s portkey_concurrency=%d status=%s", self.store.batch_id, current, status)


async def run_stage(runtime: Runtime, folder: Path, code: str, stage: Stage, inputs: str) -> str:
    runtime.ready()
    store = runtime.store
    signature = fingerprint(code, stage.name, stage.version, inputs)
    ctx = StudyContext(folder, code, runtime.settings, stage.name, signature, runtime.gateway, runtime.ocr_slots)
    row = store.db.execute("SELECT id,state,input_hash,artifact_hash FROM stage_runs WHERE code=? AND stage=? "
                           "ORDER BY id DESC LIMIT 1", (code, stage.name)).fetchone()
    reusable = getattr(stage, "reusable", None)
    if (row and row["input_hash"] == signature and ctx.artifact.is_file()
            and (reusable is None or reusable(ctx.artifact))):
        digest = sha256(ctx.artifact)
        if row["state"] == "done" and row["artifact_hash"] == digest:
            return digest
        # A process can die after atomic publication but before the SQLite commit.
        if row["state"] == "interrupted":
            try:
                saved = StageArtifact.model_validate_json(ctx.artifact.read_bytes())
            except ValidationError:
                saved = None
            if saved and (saved.input_hash, saved.stage, saved.scope) == (signature, stage.name, code):
                store.end_stage(row["id"], "done", digest)
                return digest
    run = store.begin_stage(code, stage.name, signature)
    token = runtime.active_run.set(run)
    try:
        path = await stage.run(ctx)
        if path != ctx.artifact:
            raise ValueError("Unexpected stage artifact path")
        digest = sha256(path)
        store.end_stage(run, "done", digest)
        return digest
    except (Stopped, asyncio.CancelledError, KeyboardInterrupt):
        store.end_stage(run, "interrupted")
        raise
    except Exception:
        store.end_stage(run, "failed")
        raise
    finally:
        runtime.active_run.reset(token)


@asynccontextmanager
async def acquire_runner(folder: Path, store: Store, action: str) -> AsyncIterator[None]:
    with ExitStack() as stack:
        while True:
            try:
                stack.enter_context(runner_lock(folder))
                break
            except RunnerBusy:
                if action != "resume" or store.state not in {"paused", "paused_budget"}:
                    raise
                # The previous runner finishes in-flight work before releasing its lock.
                await asyncio.sleep(0.1)
        yield


async def run_batch(folder: Path, settings: Settings, *, action: str = "run", retry: str | None = None,
                    full_check: bool = False,
                    stages: Sequence[Stage] = STAGES, batch_stage: Stage | None = None) -> BatchStatus:
    if batch_stage is None:
        batch_stage = BATCH_OUTPUTS if isinstance(stages[-1], StudyOutputs) else StubStage("batch_outputs")
    record, approved = approved_inputs(folder)
    with Store.open(folder, approved) as store:
        async with acquire_runner(folder, store, action):
            return await _execute(folder, record.schema_copy, store, settings, action, retry, stages, batch_stage,
                                  approved, full_check)


async def _execute(folder: Path, schema_copy: str, store: Store, settings: Settings, action: str,
                   retry: str | None, stages: Sequence[Stage], batch_stage: Stage,
                   approved: list[str], full_check: bool) -> BatchStatus:
    runtime = Runtime(store, settings)
    codes = store.start(action, settings.parallel.studies, runtime.cap, retry)
    try:
        if any(isinstance(stage, AIStage) for stage in stages):
            sample = sample_batch(folder, approved, settings.sample.full_check_pct, full_check)
            validator = AIStage()
            validator.prepare(sample.studies)
            stages = [validator if isinstance(stage, AIStage) else stage for stage in stages]
        schema_hash = sha256(folder / schema_copy)
        config_hash = fingerprint(settings.models.model_dump(), settings.ocr.model_dump(),
                                  settings.sample.model_dump(), settings.decision.model_dump())
        queue = iter(codes)
        output_folder = pairing_root(folder) / "input"

        async def worker() -> None:
            for code in queue:
                if store.state != "running":
                    return
                try:
                    pdf = folder / "input" / f"{code}.pdf"
                    output = output_folder / f"OPT{code[3:]}.json"
                    pdf_hash, output_hash = await asyncio.gather(asyncio.to_thread(sha256, pdf),
                                                                 asyncio.to_thread(sha256, output))
                    inputs = fingerprint(pdf_hash, output_hash, schema_hash, config_hash)
                    for stage in stages:
                        inputs = await run_stage(runtime, folder, code, stage, inputs)
                    with store.db:
                        store.db.execute("UPDATE studies SET state='completed',stage=? WHERE code=? "
                                         "AND state IN ('queued','running')", (stages[-1].name, code))
                except Stopped:
                    return
                except Exception as error:
                    # Provider errors, paths and free text can contain study data.
                    error_type = type(error).__name__
                    message = "Input file unavailable." if isinstance(error, OSError) else "Stage execution failed."
                    with store.db:
                        store.db.execute("UPDATE studies SET state='not_processed',error_type=?,error_message=? "
                                         "WHERE code=?", (error_type, message, code))
                    logger.warning("study=%s error_type=%s", code, error_type)

        async with asyncio.TaskGroup() as group:
            for _ in range(min(len(codes), settings.parallel.studies)):
                group.create_task(worker())
        unfinished = store.db.execute("SELECT 1 FROM studies WHERE state NOT IN "
                                      "('completed','not_processed') LIMIT 1").fetchone()
        if store.state == "running" and unfinished is None:
            rows = store.db.execute("SELECT s.code,s.state,s.error_type,"
                                    "(SELECT artifact_hash FROM stage_runs WHERE code=s.code AND stage=? "
                                    "ORDER BY id DESC LIMIT 1) FROM studies s ORDER BY s.code", (stages[-1].name,))
            await run_stage(runtime, folder, "batch", batch_stage, fingerprint([tuple(row) for row in rows],
                            settings.outputs.model_dump(), settings.models.validator))
            with store.db:
                store.db.execute("UPDATE batches SET state='completed' WHERE state='running'")
    except Stopped:
        pass
    finally:
        if runtime.client:
            await runtime.client.aclose()
        if store.state == "running":
            store.stop("interrupted")
    return store.status(len(stages))
