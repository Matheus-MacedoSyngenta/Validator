"""Load the batch validator configuration."""

import sysconfig
from pathlib import Path
from typing import Annotated, Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, PositiveFloat, PositiveInt, UrlConstraints, model_validator

Percentage = Annotated[float, Field(ge=0, le=100)]
ModelSlug = Annotated[str, Field(pattern=r"^@[A-Za-z0-9_.-]+/[A-Za-z0-9_./:-]+$")]


class Section(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


class Gateway(Section):
    base_url: Annotated[HttpUrl, UrlConstraints(allowed_schemes=["https"])]

    @model_validator(mode="after")
    def validate_gateway(self) -> Self:
        url = self.base_url
        if any(part is not None for part in (url.username, url.password, url.query, url.fragment)):
            raise ValueError("Gateway URL must contain only an HTTPS origin and base path")
        return self


class Models(Section):
    ocr: ModelSlug
    validator: ModelSlug
    second_opinion: ModelSlug | Literal[""]

    @model_validator(mode="after")
    def independent_opinion(self) -> Self:
        if self.second_opinion and self.validator.split("/", 1)[1] == self.second_opinion.split("/", 1)[1]:
            raise ValueError("Second opinion requires a different model")
        return self


class Parallel(Section):
    portkey_max: PositiveInt = 80
    successes_before_increase: PositiveInt = 8
    studies: PositiveInt
    ai_calls_per_study: PositiveInt
    ocr_pages: PositiveInt


class Sample(Section):
    full_check_pct: Percentage


class Budget(Section):
    max_usd_per_batch: PositiveFloat


class OCR(Section):
    dpi: PositiveInt = 200
    pages_per_call: Literal[2, 3] = 3
    min_chars: PositiveInt
    image_area_pct: Percentage


class Decision(Section):
    ocr_quote_match_pct: Annotated[float, Field(gt=0, le=100)] = 92
    max_noncritical_issue_pct: Percentage


class PairingKeys(Section):
    filenames: tuple[str, ...] = ("source_file", "source_file_name", "source_filename", "file_name", "filename")
    identifiers: tuple[str, ...] = ("study_title", "report_number", "contract_laboratory_report_number")


class BatchOutputOptions(Section):
    weak_group_pct: Percentage = 90
    human_sample_pct: Percentage = 10


class Settings(Section):
    outputs: BatchOutputOptions = BatchOutputOptions()
    pairing: PairingKeys = PairingKeys()
    portkey: Gateway
    models: Models
    parallel: Parallel
    sample: Sample
    budget: Budget
    ocr: OCR
    decision: Decision


def load_settings(path: Path | None = None) -> Settings:
    if path is None:
        path = Path("config/settings.yaml")
        if not path.exists():
            path = Path(sysconfig.get_path("data")) / "share/d2dv/config/settings.yaml"
    with path.open(encoding="utf-8") as source:
        return Settings.model_validate(yaml.safe_load(source))
