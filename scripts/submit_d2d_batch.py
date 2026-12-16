"""Send a completed Doc2Data batch to the local validator."""
import argparse
import json
import sys
from pathlib import Path

import httpx
from pydantic import BaseModel, Field


class StudyOutput(BaseModel):
    study: Path
    output: Path


class Delivery(BaseModel):
    schema_file: Path
    pairs: list[StudyOutput] = Field(min_length=1)


def submit(manifest: Path, client: httpx.Client) -> str:
    delivery = Delivery.model_validate_json(manifest.read_bytes())

    def upload(path: Path) -> str:
        with (manifest.parent / path).open("rb") as stream:
            result = client.put("/api/uploads", params={"name": path.name}, content=stream)
        result.raise_for_status()
        return result.json()["upload"]

    files = [path for pair in delivery.pairs for path in (pair.study, pair.output)]
    if not all((manifest.parent / path).is_file() for path in [delivery.schema_file, *files]):
        raise ValueError("A delivery file is missing.")
    payload = {"schema_upload": upload(delivery.schema_file),
               "pairs": [{"study": upload(pair.study), "output": upload(pair.output)} for pair in delivery.pairs]}
    result = client.post("/api/batches", json=payload)
    result.raise_for_status()
    return result.json()["batch_id"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path, help="JSON file containing schema_file and study/output pairs")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    try:
        with httpx.Client(base_url=f"http://127.0.0.1:{args.port}", trust_env=False, timeout=300) as client:
            print(submit(args.manifest, client))
    except (OSError, ValueError, httpx.HTTPError) as error:
        print(f"Batch submission failed ({type(error).__name__}). Check the delivery files and local server.", file=sys.stderr)
        sys.exit(1)
