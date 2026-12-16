"""Command-line checks for a local installation."""

import argparse
import json
import asyncio
import logging
import os
import re
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from zipfile import BadZipFile

import yaml
from pydantic import ValidationError

from d2dv.config.settings import load_settings
from d2dv.outputs.aggregate import compare
from d2dv.outputs.evaluation import compare_n8n, import_gold, score_gold
from d2dv.engine.scheduler import run_batch
from d2dv.engine.stages import STAGES
from d2dv.engine.store import Store, approved_inputs, batch_path
from d2dv.ingest.batch import ApprovalError, approve_batch, create_batch, source_for
from d2dv.portkey.client import PortkeyClient, PortkeyError


async def doctor(config: Path | None) -> int:
    try:
        settings = load_settings(config)
    except (OSError, UnicodeError, yaml.YAMLError, ValidationError):
        print("Configuration could not be read or validated. Check settings.yaml.", file=sys.stderr)
        return 1
    print("Configuration OK")
    try:
        async with PortkeyClient(settings) as gateway:
            print("PORTKEY_API_KEY present")
            try:
                node = subprocess.run(
                    ["node", "-v"], capture_output=True, text=True, timeout=10, check=True,
                ).stdout.strip()
            except (OSError, subprocess.SubprocessError):
                node = ""
            version = re.fullmatch(r"v(\d+)\.\d+\.\d+(?:-[\w.-]+)?", node)
            if version is None or int(version[1]) < 20:
                print("Install Node.js 20 or newer and add it to PATH.", file=sys.stderr)
                return 1
            print(f"Node {node}")
            started = time.monotonic()
            reply = await gateway.chat(
                settings.models.validator, [{"role": "user", "content": "Reply with OK"}],
                max_tokens=128,
            )
            print(
                f"Gateway latency_ms={(time.monotonic() - started) * 1000:.0f} "
                f"prompt_tokens={reply.usage.prompt_tokens} completion_tokens={reply.usage.completion_tokens}"
            )
            if reply.text.strip().upper() != "OK":
                print("Gateway response did not contain the expected OK reply.", file=sys.stderr)
                return 1
    except PortkeyError as error:
        print(str(error), file=sys.stderr)
        return 1
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="d2dv")
    commands = parser.add_subparsers(dest="command", required=True)
    comparison = commands.add_parser("compare-n8n", help="Compare two local study reports by exact field path")
    comparison.add_argument("n8n_report", type=Path)
    comparison.add_argument("new_report", type=Path)
    gold = commands.add_parser("gold", help="Evaluate a completed batch against human labels")
    gold_actions = gold.add_subparsers(dest="action", required=True)
    gold_import = gold_actions.add_parser("import")
    gold_import.add_argument("workbook", type=Path)
    gold_score = gold_actions.add_parser("score")
    gold_score.add_argument("batch_id")
    gold_score.add_argument("--n8n-reports", type=Path, help="Score local STYxxxx_report.json baselines on the same labels")
    serve = commands.add_parser("serve", help="Open the local batch workspace")
    serve.add_argument("--port", type=int, default=8000)
    serve.add_argument("--batches", type=Path)
    serve.add_argument("--preview-origin", help="Exact HTTPS address of a private forwarded port for remote testing")
    serve.add_argument("--config", type=Path)
    serve.add_argument("--no-browser", action="store_true")
    hosted = commands.add_parser("serve-hosted", help="Run the authenticated pilot behind an HTTPS proxy")
    hosted.add_argument("--batches", type=Path, default=Path("/var/data/batches"))
    check = commands.add_parser("doctor", help="Check the local setup and configured validator model")
    check.add_argument("--config", type=Path, help="Path to settings.yaml")
    batch = commands.add_parser("batch", help="Create or approve a batch manifest")
    actions = batch.add_subparsers(dest="action", required=True)
    create = actions.add_parser("create")
    create.add_argument("--source", required=True, action="append", type=Path)
    create.add_argument("--schema", required=True, type=Path)
    create.add_argument("--config", type=Path, help="Path to settings.yaml")
    diff = actions.add_parser("compare")
    diff.add_argument("old_id")
    diff.add_argument("new_id")
    approve = actions.add_parser("approve")
    approve.add_argument("batch_id")
    approve.add_argument("--include-medium", action="store_true")
    for name in ("run", "resume", "retry", "pause", "cancel", "status"):
        command = actions.add_parser(name)
        command.add_argument("batch_id")
        if name in {"run", "resume", "retry"}:
            command.add_argument("--config", type=Path)
        if name in {"run", "resume"}:
            command.add_argument("--full-check", action="store_true", help="Check all fields in all approved studies")
        if name == "retry":
            command.add_argument("--study", required=True)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    if args.command == "serve-hosted":
        import uvicorn
        from d2dv.web.hosted import create_hosted_app
        try:
            port = int(os.environ.get("PORT", "10000"))
            if not 1 <= port <= 65535:
                raise ValueError
        except ValueError:
            parser.error("PORT must be an integer between 1 and 65535.")
        try:
            app = create_hosted_app(args.batches)
        except ValueError as exc:
            parser.error(str(exc))
        uvicorn.run(app, host="0.0.0.0", port=port, workers=1, access_log=False)
        return 0
    if args.command == "serve":
        import uvicorn
        from d2dv.web.app import create_app
        url = f"http://127.0.0.1:{args.port}"
        root = args.batches or (Path("batches/remote-pilot") if args.preview_origin else Path("batches"))
        open_url = None if args.no_browser or args.preview_origin else url
        try:
            app = create_app(root, args.config, open_url, preview_origin=args.preview_origin)
        except ValueError as exc:
            parser.error(str(exc))
        uvicorn.run(app, host="127.0.0.1", port=args.port, access_log=False)
        return 0
    if args.command == "doctor":
        return asyncio.run(doctor(args.config))
    try:
        if args.command == "compare-n8n":
            print(json.dumps(compare_n8n(args.n8n_report, args.new_report), indent=2))
            return 0
        if args.command == "gold":
            result = (import_gold(args.workbook, Path("batches")) if args.action == "import"
                      else score_gold(batch_path(args.batch_id), args.n8n_reports))
            print(json.dumps(result, indent=2))
            return 0
        if args.action == "create":
            sources = [source_for(path, Path("batches")) for path in args.source]
            folder = create_batch(sources, args.schema, keys=load_settings(args.config).pairing)
            print(f"Batch {folder.name} awaiting approval. Manifest: {folder / 'manifest.csv'}")
        elif args.action == "compare":
            print(json.dumps(compare(batch_path(args.old_id), batch_path(args.new_id)), indent=2))
        elif args.action == "approve":
            result = approve_batch(args.batch_id, args.include_medium)
            print(f"Batch {result.batch_id} approved for {len(result.approved_studies)} studies.")
        else:
            folder = batch_path(args.batch_id)
            if args.action in {"run", "resume", "retry"}:
                result = asyncio.run(run_batch(folder, load_settings(args.config), action=args.action,
                                               full_check=getattr(args, "full_check", False), retry=getattr(args, "study", None)))
            elif args.action == "status" and not (folder / "approval.json").exists():
                print(f"Batch {folder.name} awaiting approval.")
                return 0
            else:
                _, codes = approved_inputs(folder)
                with Store.open(folder, codes) as store:
                    if args.action == "status":
                        store.recover_idle_runner(folder)
                    if args.action in {"pause", "cancel"}:
                        store.stop({"pause": "paused", "cancel": "cancelled"}[args.action])
                    result = store.status(len(STAGES))
            print(result.model_dump_json(indent=2))
    except KeyboardInterrupt:
        print("Run interrupted. Use batch run to continue from checkpoints.", file=sys.stderr)
        return 130
    except ApprovalError as error:
        print(str(error), file=sys.stderr)
        return 1
    except (BadZipFile, KeyError, OSError, ValueError, RuntimeError, sqlite3.Error, yaml.YAMLError) as error:
        print(f"{args.command} {getattr(args, 'action', '')} failed ({type(error).__name__}).", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
