"""Batch sampling and field selection for the validator."""
import csv
import hashlib
import json
import math
import random
import re
import secrets
import sysconfig
from pathlib import Path

from pydantic import BaseModel

from d2dv.engine.artifacts import write_json
from d2dv.rules.checks import FieldProof


def digest(*values: object) -> str:
    return hashlib.sha256(json.dumps(values, sort_keys=True, allow_nan=False).encode()).hexdigest()


def resource(name: str) -> Path:
    for root in (Path.cwd(), Path(__file__).resolve().parents[2]):
        path = root / name
        if path.is_file():
            return path
    return Path(sysconfig.get_path("data")) / "share/d2dv" / name


class Sample(BaseModel):
    seed: int
    forced: bool
    percentage: float
    studies: list[str]


def sample_batch(folder: Path, codes: list[str], percentage: float, force: bool) -> Sample:
    path = folder / "full_check_sample.json"
    old = Sample.model_validate_json(path.read_bytes()) if path.exists() else None
    seed = old.seed if old else secrets.randbits(64)
    forced = force or bool(old and old.forced)
    count = len(codes) if forced or len(codes) < 10 else max(1, math.ceil(percentage * len(codes) / 100))
    selected = sorted(random.Random(seed).sample(sorted(codes), count))
    result = Sample(seed=seed, forced=forced, percentage=percentage, studies=selected)
    if result != old:
        write_json(path, result)
    return result


def critical_paths() -> set[str]:
    with resource("config/fields.csv").open(encoding="utf-8-sig", newline="") as source:
        rows = csv.DictReader(source)
        if set(rows.fieldnames or []) != {"number", "group", "path", "critical"}:
            raise ValueError("Invalid field catalogue columns")
        critical = set()
        for row in rows:
            flag = row["critical"].strip().lower()
            if flag not in {"yes", "no"} or not row["path"]:
                raise ValueError("Invalid field catalogue entry")
            if flag == "yes":
                critical.add(row["path"])
        return critical


def select(fields: dict[str, FieldProof], critical: set[str], sampled: bool) -> dict[str, list[str]]:
    reasons = {}
    for path, proof in fields.items():
        why = []
        if re.sub(r"\[[^\]]*\]", "[]", path) in critical:
            why.append("critical")
        if proof.strength != "strong":
            why.append(proof.strength)
        if sampled:
            why.append("full_check")
        reasons[path] = why
    return reasons
