"""Run the 100-study acceptance benchmark with the real pipeline and an offline gateway."""
import asyncio
import csv
import json
import os
import random
import sqlite3
import subprocess
import sys
import time
from collections import Counter
from contextlib import closing
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx
import pymupdf
import respx

from d2dv.config.settings import load_settings
from d2dv.engine.scheduler import Runtime, run_batch
from d2dv.engine.store import Store
from d2dv.ingest.batch import approve_batch, create_batch
from d2dv.ingest.sources import LocalFolderSource
from d2dv.portkey.client import ChatResult

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
from test_batch_outputs import simulated
from test_rules import KITS

SEED = 901
SIZE = 100


def prepare(root: Path) -> Path:
    source = root / "inputs"
    source.mkdir()
    output = (KITS / "sispa_output_FICTITIOUS.json").read_bytes()
    for i in range(SIZE):
        name = f"kit-{i:03}"
        with pymupdf.open(KITS / "study_FICTITIOUS_FICTA-001.pdf") as pdf:
            pdf.set_metadata({"title": name})
            pdf.save(source / f"{name}.pdf")
        # JSON whitespace and PDF metadata distinguish copies during hash deduplication.
        (source / f"{name}_output.json").write_bytes(output + b" " * i)
    folder = create_batch([LocalFolderSource(source)], KITS / "sispa_schema.json", batches=root / "batches")
    assert len(approve_batch(folder.name, True, batches=folder.parent).approved_studies) == SIZE
    return folder


async def worker(folder: Path, interrupt: bool) -> None:
    settings = load_settings(ROOT / "config/settings.yaml")
    rng = random.Random(SEED + int(interrupt))
    os.environ["PORTKEY_API_KEY"] = "offline-fixture"
    with (folder / "load.csv").open("a", newline="", buffering=1) as log:
        trace = csv.writer(log)
        def event(kind: str, value: str | int) -> None:
            trace.writerow((time.time(), kind, value))

        async def respond(request: httpx.Request) -> httpx.Response:
            await asyncio.sleep(rng.uniform(1, 20))
            draw = rng.random()
            if draw < 0.06:
                status = "429" if draw < 0.02 else "500" if draw < 0.04 else "timeout"
                event("response", status)
                if status == "timeout":
                    raise httpx.ReadTimeout("Synthetic timeout")
                return httpx.Response(int(status))
            body = simulated(request).json()
            body["usage"] = {"prompt_tokens": 10, "completion_tokens": 5, "cost": "0.001"}
            event("response", 200)
            return httpx.Response(200, json=body)

        observe = Runtime.observe
        def track(runtime: Runtime, status: str, result: ChatResult | None) -> None:
            previous = runtime.limiter.limit
            observe(runtime, status, result)
            if runtime.limiter.limit != previous:
                event("limit", runtime.limiter.limit)

        original = Store.end_stage
        def checkpoint(store: Store, run: int, state: str, digest: str | None = None) -> None:
            original(store, run, state, digest)
            if interrupt and state == "done" and store.db.execute(
                "SELECT count(*) FROM stage_runs WHERE stage='study_outputs' AND state='done'"
            ).fetchone()[0] == 5:
                os._exit(82)

        event("start", settings.parallel.ai_calls_per_study)
        with respx.mock(assert_all_mocked=True) as router, patch.object(Runtime, "observe", track), patch.object(Store, "end_stage", checkpoint):
            router.post(str(settings.portkey.base_url) + "/chat/completions").mock(side_effect=respond)
            status = await run_batch(folder, settings)
        assert status.state == "completed" and status.counts == {"completed": SIZE}
        assert status.completed_stages == status.total_stages == SIZE * 5 + 1
        assert json.loads((folder / "work/batch_outputs.json").read_bytes())["status"] == "done"
        (folder / "load-status.json").write_text(status.model_dump_json(), encoding="utf-8")


def benchmark(root: Path) -> None:
    folder = prepare(root)
    started = time.time()
    args = [sys.executable, str(Path(__file__).resolve()), str(folder)]
    first = subprocess.run([*args, "interrupt"], cwd=ROOT)
    assert first.returncode == 82
    with closing(sqlite3.connect(folder / "engine.sqlite")) as db:
        completed = db.execute("SELECT code,stage FROM stage_runs WHERE state='done'").fetchall()
    stamps = {path: path.stat().st_mtime_ns for code, stage in completed
              for path in [folder / "work" / code / f"{stage}.json"]}
    assert stamps
    subprocess.run([*args, "resume"], cwd=ROOT, check=True)
    elapsed = time.time() - started
    assert all(p.stat().st_mtime_ns == stamp for p, stamp in stamps.items())
    with (folder / "load.csv").open(newline="") as stream:
        events = list(csv.reader(stream))
    responses = Counter(value for _, kind, value in events if kind == "response")
    assert all(responses[k] for k in ("200", "429", "500", "timeout"))
    curve = [(round(float(t) - started), int(v)) for t, kind, v in events if kind in ("limit", "start")]
    assert any(b[1] > a[1] for a, b in zip(curve, curve[1:]))
    assert any(b[1] < a[1] for a, b in zip(curve, curve[1:]))
    status = json.loads((folder / "load-status.json").read_bytes())
    paid = responses["200"]
    assert Decimal(status["cost_usd"]) == paid * Decimal("0.001")
    assert (status["prompt_tokens"], status["completion_tokens"], status["unpriced_calls"]) == (paid*10, paid*5, 0)
    assert len(list((folder / "reports").glob("STY*_report.json"))) == SIZE
    print(json.dumps(dict(studies=SIZE, seconds=round(elapsed, 2), studies_per_hour=round(SIZE*3600/elapsed, 2),
                          reused=len(stamps), responses=responses, curve=curve, status=status)))


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[2] in ("interrupt", "resume"):
        asyncio.run(worker(Path(sys.argv[1]), sys.argv[2] == "interrupt"))
    elif len(sys.argv) == 1:
        with TemporaryDirectory() as workspace:
            benchmark(Path(workspace))
    else:
        raise SystemExit("Usage: python scripts/load_test.py")
