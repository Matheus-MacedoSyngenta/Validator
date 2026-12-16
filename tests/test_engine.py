"""Engine acceptance checks with approved fictitious batches and offline stages."""

import asyncio
import json
import random
import sqlite3
import subprocess
import sys
from collections import Counter
from pathlib import Path

import httpx
import pymupdf
import pytest
import respx

from d2dv.config.settings import Settings, load_settings
from d2dv.engine.scheduler import run_batch
from d2dv.engine.stages import STAGES, StubStage, StudyContext
from d2dv.ingest.batch import ApprovalError, approve_batch, create_batch
from d2dv.ingest.sources import LocalFolderSource

ROOT = Path(__file__).resolve().parents[1]
KITS = ROOT / "tests/kits"


def prepare(root: Path, size: int, approve: bool = True) -> Path:
    source = root / "source"
    source.mkdir()
    for i in range(size):
        stem = f"fixture-{i:04}"
        with pymupdf.open(KITS / "study_FICTITIOUS_FICTA-001.pdf") as pdf:
            pdf.set_metadata({"title": stem})
            pdf.save(source / f"{stem}.pdf")
        (source / f"{stem}.json").write_text(json.dumps({"file_name": f"{stem}.pdf"}), encoding="utf-8")
    batches = root / "batches"
    folder = create_batch([LocalFolderSource(source)], KITS / "fish_schema.json", batches=batches)
    if approve:
        approve_batch(folder.name, batches=batches)
    return folder


def config(workers: int = 2) -> Settings:
    data = load_settings(ROOT / "config/settings.yaml").model_dump()
    data["parallel"].update(studies=workers, ai_calls_per_study=2, portkey_max=3, successes_before_increase=1)
    return Settings.model_validate(data)


# Keep the CLI/interrupt tests offline while exercising the real scheduler and subprocess.
OFFLINE = """
from d2dv.ai.stage import AIStage
from d2dv.engine.stages import StubStage
from d2dv.engine.stages import EvidenceStage, StudyOutputs, BatchOutputs
for stage in (AIStage, EvidenceStage, StudyOutputs, BatchOutputs):
    stage.run = StubStage.run
    stage.reusable = lambda self, path: True
"""

def cli(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, "-c", OFFLINE + "\nfrom d2dv.cli import main\nraise SystemExit(main())",
                           "batch", *args], cwd=root,
                          text=True, capture_output=True, timeout=40)


@pytest.mark.parametrize("hard_kill", [False, True])
def test_cli_interrupt_and_recover_twenty(tmp_path: Path, hard_kill: bool) -> None:
    folder = prepare(tmp_path, 20)
    # Deliver an actual SIGINT inside the child's main thread, also on Windows CI.
    script = OFFLINE + """
import os, signal, sys
from d2dv.cli import main
from d2dv.engine.store import Store
original = Store.end_stage
done = 0
def interrupt(self, run, state, digest=None):
    global done
    original(self, run, state, digest)
    done += state == 'done'
    if done == 12:
        if mode == 'kill':
            os._exit(82)
        signal.raise_signal(signal.SIGINT)
Store.end_stage = interrupt
mode = sys.argv.pop()
sys.argv = ['d2dv', 'batch', 'run', *sys.argv[1:]]
"""
    opts = [folder.name, "--config", str(ROOT / "config/settings.yaml")]
    first = subprocess.run([sys.executable, "-c", script + "\nraise SystemExit(main())", *opts,
                            "kill" if hard_kill else "interrupt"], cwd=tmp_path, capture_output=True, timeout=40)
    assert first.returncode == (82 if hard_kill else 130), first.stderr
    previous = {p: p.stat().st_mtime_ns for p in (folder / "work").glob("STY*/*.json")}
    assert 0 < len(previous) < 100
    interrupted = json.loads(cli(tmp_path, "status", folder.name).stdout)
    assert interrupted["state"] == "interrupted"
    resumed = cli(tmp_path, "run", *opts)
    assert resumed.returncode == 0, resumed.stderr
    assert {p: p.stat().st_mtime_ns for p in previous} == previous
    status = json.loads(cli(tmp_path, "status", folder.name).stdout)
    assert status["state"] == "completed" and status["counts"] == {"completed": 20}
    assert status["completed_stages"] == status["total_stages"] == 101
    with sqlite3.connect(folder / "engine.sqlite") as db:
        assert db.execute("SELECT COUNT(*) FROM stage_runs WHERE state='done'").fetchone()[0] == 101


async def test_parallel_failure_retry_and_hashes(tmp_path: Path) -> None:
    folder = prepare(tmp_path, 5)
    calls: Counter[str] = Counter()
    active = peak = 0
    rng = random.Random(10)

    class SometimesFails(StubStage):
        async def run(self, ctx: StudyContext) -> Path:
            nonlocal active, peak
            calls[ctx.code] += 1
            active += 1
            peak = max(peak, active)
            try:
                await asyncio.sleep(rng.uniform(0.005, 0.02))
                if ctx.code == "STY0002" and calls[ctx.code] == 1:
                    raise ValueError("private synthetic field")
                return await super().run(ctx)
            finally:
                active -= 1

    stages = [STAGES[0], SometimesFails("rules"), StubStage("ai_check"), StubStage("evidence"), StubStage("study_outputs")]
    result = await run_batch(folder, config(), stages=stages)
    assert peak == 2 and result.counts == {"completed": 4, "not_processed": 1}
    with sqlite3.connect(folder / "engine.sqlite") as db:
        assert db.execute("SELECT error_type,error_message FROM studies WHERE state='not_processed'").fetchone() == (
            "ValueError", "Stage execution failed.")
    await run_batch(folder, config(), stages=stages, action="retry", retry="STY0002")
    assert list(sorted(calls.values())) == [1, 1, 1, 1, 2]
    await run_batch(folder, config(), stages=stages)
    assert sum(calls.values()) == 6
    (folder / "input/OPT0003.json").write_text("{}", encoding="utf-8")
    await run_batch(folder, config(), stages=stages)
    assert calls["STY0003"] == 2 and sum(calls.values()) == 7


async def test_control_and_approval(tmp_path: Path) -> None:
    folder = prepare(tmp_path, 3, approve=False)
    with pytest.raises(ApprovalError, match="Approve"):
        await run_batch(folder, config())
    approve_batch(folder.name, batches=folder.parent)
    entered, finish = asyncio.Event(), asyncio.Event()

    class WaitingStage(StubStage):
        async def run(self, ctx: StudyContext) -> Path:
            entered.set()
            await finish.wait()
            return await STAGES[0].run(ctx)

    stages = [WaitingStage("read_pdf"), STAGES[1], StubStage("ai_check"), StubStage("evidence"), StubStage("study_outputs")]
    job = asyncio.create_task(run_batch(folder, config(), stages=stages))
    await asyncio.wait_for(entered.wait(), 5)
    with pytest.raises(ApprovalError, match="active runner"):
        await run_batch(folder, config())
    assert json.loads(cli(tmp_path, "pause", folder.name).stdout)["state"] == "paused"
    resumed = asyncio.create_task(run_batch(folder, config(), action="resume", stages=stages))
    await asyncio.sleep(0.02)
    assert not resumed.done()
    finish.set()
    assert (await job).state == "paused"
    assert (await resumed).counts == {"completed": 3}


async def test_cancel(tmp_path: Path) -> None:
    folder = prepare(tmp_path, 2)
    assert cli(tmp_path, "cancel", folder.name).returncode == 0
    with pytest.raises(ApprovalError, match="cancelled"):
        await run_batch(folder, config(), action="resume")
    assert not list((folder / "work").glob("**/*.json"))


async def test_real_client_budget_and_adaptive_limit(
    tmp_path: Path, respx_mock: respx.MockRouter, monkeypatch: pytest.MonkeyPatch,
) -> None:
    folder = prepare(tmp_path, 3)
    settings = config(1)
    cap = settings.budget.model_copy(update={"max_usd_per_batch": 0.03})
    settings = settings.model_copy(update={"budget": cap})
    monkeypatch.setenv("PORTKEY_API_KEY", "fictitious-local-test")
    limits = []
    reply = {"choices": [{"message": {"content": "OK"}, "finish_reason": "stop"}],
             "usage": {"prompt_tokens": 2, "completion_tokens": 1, "cost": "0.03"}}
    route = respx_mock.post(str(settings.portkey.base_url) + "/chat/completions").mock(
        side_effect=[httpx.Response(429), httpx.Response(200, json=reply)])

    class UsesGateway(StubStage):
        async def run(self, ctx: StudyContext) -> Path:
            client = ctx.gateway()
            assert client.limiter.limit == 2
            await client.chat(ctx.settings.models.validator, [{"role": "user", "content": "OK"}], max_tokens=8)
            limits.append(client.limiter.limit)
            # The next request in the same stage must also honor the budget.
            await client.chat(ctx.settings.models.validator, [], max_tokens=8)
            return await super().run(ctx)

    stages = [*STAGES[:2], UsesGateway("ai_check"), StubStage("evidence"), StubStage("study_outputs")]
    result = await run_batch(folder, settings, stages=stages)
    assert route.call_count == 2 and limits == [2]
    assert result.state == "paused_budget" and result.counts == {"paused_budget": 3}
    assert str(result.cost_usd) == "0.03" and result.prompt_tokens == 2 and result.completion_tokens == 1
    with pytest.raises(ApprovalError, match="budget"):
        await run_batch(folder, settings, action="resume")
