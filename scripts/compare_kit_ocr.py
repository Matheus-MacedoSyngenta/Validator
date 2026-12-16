"""Run both configured models as OCR on the same fictitious scanned kit."""

import shutil
import asyncio
from pathlib import Path

import yaml

from d2dv.config.settings import load_settings
from d2dv.engine.scheduler import run_batch
from d2dv.engine.stages import STAGES
from d2dv.ingest.batch import approve_batch, create_batch
from d2dv.ingest.sources import UploadSource
from d2dv.reading.stage import Reading

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    kits = ROOT / "tests/kits"
    batches = ROOT / "batches"
    settings = load_settings(ROOT / "config/settings.yaml")
    # Give the two known kit copies matching stems for the normal manifest approval flow.
    inputs = batches / "_ocr_comparison/inputs"
    inputs.mkdir(parents=True, exist_ok=True)
    pdf = inputs / "FICTA-001.pdf"
    output = inputs / "FICTA-001_output.json"
    shutil.copyfile(kits / "2_study_FICTITIOUS_FICTA-001_partly_scanned.pdf", pdf)
    shutil.copyfile(kits / "2_d2d_output_FICTITIOUS_one_line.json", output)
    failed = False
    for model in (settings.models.ocr, settings.models.validator):
        folder = create_batch([UploadSource([pdf, output])], kits / "fish_schema.json", batches=batches)
        approve_batch(folder.name, include_medium=True, batches=batches)
        config = settings.model_dump(mode="json")
        config["models"]["ocr"] = model
        path = folder / "ocr-settings.yaml"
        path.write_text(yaml.safe_dump(config), encoding="utf-8")
        run = asyncio.run(run_batch(folder, load_settings(path), stages=STAGES[:1]))
        artifact = folder / "work/STY0001/read_pdf.json"
        if run.counts.get("completed") != 1 or not artifact.is_file():
            print(f"{model}: batch run failed", flush=True)
            failed = True
            continue
        reading = Reading.model_validate_json(artifact.read_bytes())
        errors = sorted({page.ocr_error for page in reading.pages if page.ocr_error})
        print(f"{model}: OCR pages={reading.ocr_pages}, uncertain={reading.uncertain_pages}, "
              f"cached={reading.cache_hits}, tokens={reading.usage.prompt_tokens}+{reading.usage.completion_tokens}, "
              f"reported USD={reading.usage.cost_usd}, unpriced calls={reading.usage.unpriced_calls}. "
              f"Artifact: {artifact}", flush=True)
        if errors:
            print("OCR diagnostics: " + " ".join(errors), flush=True)
            failed = True
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
