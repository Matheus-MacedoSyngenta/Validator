"""Stage contract and Phase 2 placeholders."""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol

from pydantic import BaseModel

from d2dv.ai.stage import AIStage
from d2dv.evidence.stage import EvidenceStage
from d2dv.outputs.study import StudyOutputs
from d2dv.outputs.batch import BatchOutputs
from d2dv.config.settings import Settings
from d2dv.engine.artifacts import write_json
from d2dv.reading.stage import PageSlots, ReadPDF
from d2dv.rules.stage import RulesStage
from d2dv.portkey.client import PortkeyClient


class StageArtifact(BaseModel):
    scope: str
    stage: str
    input_hash: str
    status: Literal["stub", "done", "partial"] = "stub"


@dataclass
class StudyContext:
    batch: Path
    code: str
    settings: Settings
    stage: str
    input_hash: str
    gateway: Callable[[], PortkeyClient]
    ocr_slots: PageSlots

    @property
    def artifact(self) -> Path:
        directory = self.batch / "work"
        if self.code != "batch":
            directory /= self.code
        return directory / f"{self.stage}.json"


class Stage(Protocol):
    name: str
    version: str

    async def run(self, study_ctx: StudyContext) -> Path: ...


@dataclass(frozen=True)
class StubStage:
    name: str
    version: str = "stub-1"

    async def run(self, study_ctx: StudyContext) -> Path:
        await asyncio.sleep(0)
        artifact = StageArtifact(scope=study_ctx.code, stage=self.name, input_hash=study_ctx.input_hash)
        return write_json(study_ctx.artifact, artifact)


STAGES = (ReadPDF(), RulesStage(), AIStage(), EvidenceStage(), StudyOutputs())
BATCH_OUTPUTS = BatchOutputs()
