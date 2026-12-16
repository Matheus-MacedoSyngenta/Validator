"""Generate local, checkpointed narratives through the shared corporate gateway."""
import json
import re
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ValidationError

from d2dv.ai.selection import digest
from d2dv.engine.artifacts import write_json
from d2dv.portkey.client import PortkeyError
from .aggregate import Row

if TYPE_CHECKING:
    from d2dv.engine.stages import StudyContext


class Narrative(BaseModel):
    status: Literal["ready", "unavailable", "filtered", "no_examples"]
    text: str = ""
    dropped_sentences: int = 0


def cited_paragraph(text: str, allowed: set[str]) -> Narrative:
    kept = []
    dropped = 0
    for sentence in re.split(r"(?<=[.!?])\s+|\n+", text.strip()):
        if not sentence:
            continue
        mentions = set(re.findall(r"\bSTY[\w-]*\d[\w-]*\b", sentence.upper()))
        brackets = re.findall(r"\[([^\]]*)\]", sentence)
        if brackets and set(brackets) <= allowed and mentions == set(brackets):
            kept.append(sentence)
        else:
            dropped += 1
    return Narrative(status="ready" if kept and not dropped else "filtered", text=" ".join(kept),
                     dropped_sentences=dropped)


async def narrate(ctx: "StudyContext", scope: str, stats: Row, prompt: str, version: str) -> Narrative:
    allowed = {ex["study"] for ex in stats["examples"]}
    if not allowed:
        return Narrative(status="no_examples")
    payload = {"scope": scope, **stats}
    model = ctx.settings.models.validator
    key = digest(version, model, payload)
    path = ctx.batch / "work/narratives" / f"{key}.json"
    try:
        return Narrative.model_validate_json(path.read_bytes())
    except (FileNotFoundError, ValidationError):
        pass
    messages = [{"role": "system", "content": prompt},
                {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}]
    for attempt in range(2):
        try:
            reply = await ctx.gateway().chat(model, messages, max_tokens=512)
        except PortkeyError:
            return Narrative(status="unavailable")
        if reply.finish_reason == "stop":
            result = cited_paragraph(reply.text, allowed)
            if result.text:
                write_json(path, result)
                return result
        if attempt == 0:
            messages.append({"role": "user", "content": "Use one short sentence about the supplied counts. "
                             "End the sentence with one of the provided example study codes in square brackets."})
    return Narrative(status="unavailable")
