"""Local pilot API and static batch workspace."""
import asyncio
import csv
import json
import re
import shutil
import time
import sqlite3
import webbrowser
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated, AsyncIterator, Literal
from uuid import uuid4
from zipfile import BadZipFile

from fastapi import FastAPI, HTTPException, Path as ApiPath, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, HttpUrl
from starlette.middleware.trustedhost import TrustedHostMiddleware

from d2dv.ai.selection import resource
from d2dv.config.settings import load_settings
from d2dv.engine.scheduler import run_batch
from d2dv.engine.stages import STAGES
from d2dv.engine.store import Store, approved_inputs, batch_path, runner_lock
from d2dv.ingest.batch import OUTPUTS, STUDIES, Approval, ApprovalError, approve_batch, create_batch, pairing_root, source_for
from d2dv.ingest.sharepoint import Graph, Library, SharePointError, SharePointSource
from d2dv.ingest.sources import SourceReadError
from d2dv.outputs.reviews import Mark, record_mark, snapshot
from .exports import refresh_excel

STATIC = Path(__file__).with_name("static")
Study = Annotated[str, ApiPath(pattern=r"^STY\d{4}$")]


class DeclaredPair(BaseModel):
    study: str
    output: str


class Sources(BaseModel):
    study_uploads: list[str] = Field(default_factory=list)
    output_uploads: list[str] = Field(default_factory=list)
    sharepoint_links: list[str] = Field(default_factory=list)
    pairs: list[DeclaredPair] = Field(default_factory=list)
    uploads: list[str] = Field(default_factory=list)
    folders: list[str] = Field(default_factory=list)
    schema_upload: str | None = None
    schema_path: str | None = None


class Selection(BaseModel):
    assignments: dict[str, str] | None = None
    include_medium: bool = False
    exclude: list[str] = Field(default_factory=list)


class Command(BaseModel):
    action: Literal["run", "resume", "pause", "cancel", "retry"]
    study: str | None = Field(default=None, pattern=r"^STY\d{4}$")
    full_check: bool = False


def study_progress(db: sqlite3.Connection) -> list[dict]:
    averages = dict(db.execute("SELECT stage,AVG(duration) FROM stage_runs WHERE state='done' GROUP BY stage"))
    fallback = sum(averages.values()) / len(averages) if averages else None
    latest: dict[str, dict] = {}
    for code, stage, state, started in db.execute("SELECT code,stage,state,started FROM stage_runs WHERE id IN "
            "(SELECT MAX(id) FROM stage_runs WHERE code!='batch' GROUP BY code,stage)"):
        latest.setdefault(code, {})[stage] = (state, started)
    rows = []
    now = time.time()
    for row in db.execute("SELECT code,state,stage,error_message FROM studies ORDER BY code"):
        history = latest.get(row["code"], {})
        remaining = [s.name for s in STAGES if history.get(s.name, (None,))[0] != "done"]
        eta = None
        if not remaining:
            eta = 0
        elif fallback is not None and row["state"] in {"running", "queued"}:
            eta = sum(max(0, averages.get(s, fallback) - (now-history[s][1] if
                      s in history and history[s][0] == "running" else 0)) for s in remaining)
        rows.append(dict(row, completed_stages=len(STAGES)-len(remaining),
                         eta_seconds=round(eta) if eta is not None else None))
    return rows


def create_app(root: Path = Path("batches"), config: Path | None = None, open_url: str | None = None,
               *, preview_origin: str | None = None, temporary_storage: bool = False) -> FastAPI:
    hosts = ["127.0.0.1", "localhost"]
    if preview_origin is not None:
        try:
            url = HttpUrl(preview_origin)
            if (url.scheme != "https" or not url.host or "*" in url.host or url.path != "/"
                    or any(x is not None for x in (url.query, url.fragment, url.username, url.password))):
                raise ValueError
        except ValueError:
            raise ValueError("Use the HTTPS origin of the validator, including only its host and optional port.") from None
        hosts.append(url.host)
        preview_origin = str(url).rstrip("/")
    root = root.resolve()
    jobs: dict[str, asyncio.Task] = {}
    failures: dict[str, str] = {}
    uploaded: dict[str, Path] = {}

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        root.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix="d2dv-upload-") as temp:
            app.state.upload_dir = Path(temp)
            if open_url:
                asyncio.get_running_loop().call_later(.5, webbrowser.open, open_url)
            yield
            for bid in list(jobs):
                folder = batch_path(bid, root)
                _, codes = approved_inputs(folder)
                with Store.open(folder, codes) as store:
                    store.stop("paused")
            await asyncio.gather(*list(jobs.values()), return_exceptions=True)
            uploaded.clear()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=hosts)

    @app.middleware("http")
    async def local_origin(request: Request, call_next):
        origin = request.headers.get("origin")
        permitted_origins = {preview_origin}
        if preview_origin is None or request.url.hostname in ("127.0.0.1", "localhost"):
            permitted_origins.add(str(request.base_url).rstrip("/"))
        if request.method != "GET" and (request.headers.get("sec-fetch-site") == "cross-site" or
                (origin is not None and origin not in permitted_origins)):
            return JSONResponse({"detail": "Use the validator page to make this request."}, status_code=403)
        response = await call_next(request)
        if request.url.path.startswith("/viewer/"):
            response.headers["Content-Security-Policy"] = (
                "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                "img-src data:; connect-src 'none'; base-uri 'none'; form-action 'none'")
        elif request.url.path == "/":
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'")
        if request.url.path.startswith(("/api/", "/viewer/")):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(ApprovalError)
    async def conflict(request: Request, error: ApprovalError) -> JSONResponse:
        return JSONResponse({"detail": str(error)}, status_code=409)

    def folder_for(bid: str) -> Path:
        try:
            return batch_path(bid, root)
        except ApprovalError:
            raise HTTPException(404, "Batch not found.") from None

    def status(bid: str, rows: bool = True) -> dict:
        folder = folder_for(bid)
        record = json.loads((folder / "batch.json").read_bytes())
        result = dict(batch_id=bid, schema=record["schema_name"], state="awaiting_approval", runner_active=bid in jobs,
                      created=(folder / "batch.json").stat().st_mtime, error=failures.get(bid))
        if (folder / "approval.json").exists():
            _, codes = approved_inputs(folder)
            with Store.open(folder, codes) as store:
                store.recover_idle_runner(folder)
                result.update(store.status(len(STAGES)).model_dump(mode="json"))
                if rows:
                    result["studies"] = study_progress(store.db)
        result["has_results"] = (folder / "reports/batch_summary.json").exists()
        return result

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(STATIC / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.get("/api/workspace")
    def workspace() -> dict:
        return {"server_folders": preview_origin is None, "temporary_storage": temporary_storage}

    @app.put("/api/uploads")
    async def upload(name: str, request: Request) -> dict:
        reserved = re.fullmatch(r"(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?", name, re.I)
        if (not name or Path(name).name != name or re.search(r'[<>:"/\\|?*\x00-\x1f]', name)
                or name.endswith((".", " ")) or reserved):
            raise HTTPException(400, "Invalid file name.")
        token = uuid4().hex
        directory = app.state.upload_dir / token
        directory.mkdir()
        try:
            dest = directory / name
            with dest.open("xb") as stream:
                async for chunk in request.stream():
                    stream.write(chunk)
            uploaded[token] = dest
        except BaseException:
            shutil.rmtree(directory)
            raise
        return {"upload": token}

    @app.get("/api/sources/sharepoint")
    def sharepoint_status() -> dict:
        if preview_origin is not None:
            return {"available": False, "reason": "Use file or ZIP uploads in the remote pilot."}
        try:
            library = Library.configured()
            if library is None:
                return {"available": False, "reason": "SharePoint is not configured."}
            Graph(library).root()
            return {"available": True}
        except SharePointError as exc:
            return {"available": False, "reason": str(exc)}

    @app.post("/api/batches", status_code=201)
    async def create(body: Sources) -> dict:
        if preview_origin is not None and (body.folders or body.schema_path is not None or body.sharepoint_links):
            raise HTTPException(400, "Upload the batch files and schema from your device for the remote pilot.")
        ordered = body.study_uploads + body.output_uploads
        automatic = body.uploads or body.folders or body.sharepoint_links
        if (ordered and body.pairs) or (automatic and (ordered or body.pairs)):
            raise HTTPException(400, "Submit ordered or declared pairs separately from other sources.")
        if ordered and not (body.study_uploads and body.output_uploads):
            raise HTTPException(400, "Choose at least one study and one output.")
        if bool(body.schema_path) == bool(body.schema_upload) or not (ordered or body.pairs or automatic):
            raise HTTPException(400, "Select a schema and at least one source.")
        files = ordered or [token for pair in body.pairs for token in (pair.study, pair.output)] or body.uploads
        tokens = set(files + ([body.schema_upload] if body.schema_upload else []))
        if (ordered or body.pairs) and (len(set(files)) != len(files) or body.schema_upload in files):
            raise HTTPException(400, "Use distinct uploads for each study, output and schema.")
        if not tokens <= uploaded.keys():
            raise HTTPException(400, "Upload expired or in use. Select the files again.")
        if (any(uploaded[t].suffix.lower() not in STUDIES for t in body.study_uploads) or
                any(uploaded[t].suffix.lower() not in OUTPUTS for t in body.output_uploads)):
            raise HTTPException(400, "Choose a study report in Studies and a JSON or TXT extraction in Outputs.")
        # Reserve all uploads before the worker yields control to concurrent submissions.
        reserved = {token: uploaded.pop(token) for token in tokens}
        try:
            paths = [reserved[t] for t in files] + [Path(f) for f in body.folders]
            schema = reserved[body.schema_upload] if body.schema_upload else Path(body.schema_path)
            declared = {str(reserved[p.study].resolve()): str(reserved[p.output].resolve()) for p in body.pairs} or None
            study_paths = [str(reserved[t].resolve()) for t in body.study_uploads]
            output_paths = [str(reserved[t].resolve()) for t in body.output_uploads]
            upload_order: dict[str, str | None] = dict.fromkeys(study_paths)
            upload_order.update(zip(study_paths, output_paths))
            sources = [source_for(p, root) for p in paths]
            if body.sharepoint_links:
                library = Library.configured()
                if library is None:
                    raise SharePointError("Configure a SharePoint library before importing links.")
                sources.append(SharePointSource(library, body.sharepoint_links))
            folder = await asyncio.to_thread(create_batch, sources, schema, batches=root,
                                             keys=load_settings(config).pairing, declared=declared, upload_order=upload_order or None)
        except SourceReadError as exc:
            uploaded.update(reserved)
            raise HTTPException(400, str(exc)) from None
        except (OSError, ValueError, BadZipFile):
            uploaded.update(reserved)
            raise HTTPException(400, "Check the source, schema and any declared study/output pairs.") from None
        except BaseException:
            uploaded.update(reserved)
            raise
        for path in reserved.values():
            shutil.rmtree(path.parent, ignore_errors=True)
        return {"batch_id": folder.name}

    @app.get("/api/batches")
    def batches() -> list[dict]:
        ids = [p.name for p in root.iterdir() if re.fullmatch("[a-f0-9]{32}", p.name) and (p / "batch.json").is_file()]
        return sorted((status(bid, False) for bid in ids), key=lambda r: r["created"], reverse=True)

    @app.get("/api/batches/{bid}")
    def batch_status(bid: str) -> dict:
        return status(bid)

    @app.get("/api/batches/{bid}/manifest")
    def manifest(bid: str) -> dict:
        folder = folder_for(bid)
        path = folder / "approval.json"
        approval = Approval.model_validate_json(path.read_bytes()) if path.exists() else None
        source = pairing_root(folder, approval) if approval else folder
        with (source / "manifest.csv").open(encoding="utf-8-sig", newline="") as stream:
            return {"rows": list(csv.DictReader(stream)), "approval": approval}

    @app.post("/api/batches/{bid}/approve")
    def approve(bid: str, body: Selection) -> Approval:
        folder_for(bid)
        return approve_batch(bid, body.include_medium, batches=root, exclude=tuple(body.exclude), assignments=body.assignments)

    @app.post("/api/batches/{bid}/commands", status_code=202)
    async def command(bid: str, body: Command) -> dict:
        folder = folder_for(bid)
        _, codes = approved_inputs(folder)
        with Store.open(folder, codes) as store:
            if body.action in ("pause", "cancel"):
                store.stop("paused" if body.action == "pause" else "cancelled")
                return {"state": store.state}
            store.recover_idle_runner(folder)
            if bid in jobs or store.state == "running":
                raise ApprovalError("The batch runner is active.")
            if store.state == "cancelled" or (store.state.startswith("paused") and body.action != "resume"):
                raise ApprovalError("This action is unavailable in the current state.")
            if body.action == "retry" and (not body.study or not store.db.execute(
                "SELECT 1 FROM studies WHERE code=? AND state='not_processed'", (body.study,)).fetchone()):
                raise ApprovalError("Select a study marked not processed.")
        settings = load_settings(config)
        async def execute() -> None:
            try:
                def worker() -> None:
                    asyncio.run(run_batch(folder, settings, action=body.action,
                                          retry=body.study if body.action == "retry" else None,
                                          full_check=body.full_check))
                await asyncio.to_thread(worker)
            except ApprovalError as exc:
                failures[bid] = str(exc)
            except Exception as exc:
                failures[bid] = f"Batch execution failed ({type(exc).__name__})."
            finally:
                jobs.pop(bid, None)
        failures.pop(bid, None)
        jobs[bid] = asyncio.create_task(execute())
        return {"state": "starting"}

    @app.get("/api/batches/{bid}/views/{view}")
    def views(bid: str, view: Literal["summary", "detailed"]) -> FileResponse:
        path = folder_for(bid) / "reports" / f"batch_{view}.json"
        if not path.is_file():
            raise HTTPException(404, "Batch results are not available yet.")
        return FileResponse(path, media_type="application/json")

    def study_file(bid: str, study: str, kind: str) -> Path:
        folder = folder_for(bid)
        _, codes = approved_inputs(folder)
        if study not in codes:
            raise HTTPException(404, "Study not found.")
        name = f"{study}_report.json" if kind == "report" else f"OPT{study[3:]}_organized.json"
        path = folder / "reports" / name
        if not path.is_file():
            raise HTTPException(404, "Study output is not available yet.")
        return path

    @app.get("/api/batches/{bid}/studies/{study}/{kind}")
    def download_study(bid: str, study: Study, kind: Literal["report", "organized"]) -> FileResponse:
        path = study_file(bid, study, kind)
        return FileResponse(path, filename=path.name)

    @app.get("/viewer/{bid}/{study}", response_class=HTMLResponse)
    def viewer(bid: str, study: Study) -> str:
        template = resource("reference/front/validator_page_v5.html").read_text(encoding="utf-8")
        data = study_file(bid, study, "report").read_text(encoding="utf-8").replace("<", "\\u003c")
        # Batch reviews are recorded in SQLite from the Detailed tab.
        return template.replace("__REPORT_JSON__", data, 1).replace("</head>",
            '<style>#rTabs [data-t="spot"],#r-spot{display:none!important}</style></head>', 1)

    @app.get("/api/batches/{bid}/reviews")
    def reviews(bid: str) -> dict:
        folder = folder_for(bid)
        _, codes = approved_inputs(folder)
        with Store.open(folder, codes) as store:
            marks, rates = snapshot(folder, store.db)
        return {"marks": [dict(study=s, field=f, **m) for (s, f), m in marks.items()], "metrics": rates}

    @app.get("/api/batches/{bid}/history/{study}")
    def history(bid: str, study: Study, field: str) -> dict:
        folder = folder_for(bid)
        _, codes = approved_inputs(folder)
        with Store.open(folder, codes) as store:
            events = [dict(r) for r in store.db.execute(
                "SELECT * FROM review_events WHERE study=? AND field=? ORDER BY id DESC", (study, field))]
        marker = folder / "work" / study / "study_outputs.json"
        if not marker.is_file():
            raise HTTPException(404, "Study output not available.")
        checksum = json.loads(marker.read_bytes())["report_sha256"]
        revision = next((e["id"] for e in events if e["report_hash"] == checksum), 0)
        return dict(events=events, report_hash=checksum, revision=revision)

    @app.post("/api/batches/{bid}/reviews")
    def mark(bid: str, body: Mark) -> dict:
        folder = folder_for(bid)
        _, codes = approved_inputs(folder)
        with runner_lock(folder), Store.open(folder, codes) as store:
            if store.state != "completed" or body.study not in codes:
                raise ApprovalError("Wait for the batch to complete before reviewing.")
            revision = record_mark(folder, store.db, body)
            try:
                refresh_excel(folder, store.db)
            except PermissionError:
                return dict(revision=revision, excel_pending=True)
            return dict(revision=revision, excel_pending=False)

    @app.get("/api/batches/{bid}/excel")
    def excel(bid: str) -> FileResponse:
        folder = folder_for(bid)
        path = folder / "exports" / f"BATCH_{bid}.xlsx"
        if not path.is_file():
            raise HTTPException(404, "Workbook not available yet.")
        _, codes = approved_inputs(folder)
        with runner_lock(folder), Store.open(folder, codes) as store:
            if store.db.execute("SELECT MAX(id) FROM review_events").fetchone()[0] and (
                not (folder / "work/review_export.json").exists() or
                json.loads((folder / "work/review_export.json").read_bytes()) !=
                    store.db.execute("SELECT MAX(id) FROM review_events").fetchone()[0]):
                try:
                    refresh_excel(folder, store.db)
                except PermissionError:
                    raise HTTPException(409, "Close the workbook in Excel and download again.") from None
        return FileResponse(path, filename=path.name)

    return app
