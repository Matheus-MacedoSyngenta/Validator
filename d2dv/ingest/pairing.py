"""Evidence-based one-to-one assignment of outputs to studies."""

import re
import unicodedata
from collections import defaultdict, deque
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

from rapidfuzz import fuzz, process

from d2dv.config.settings import PairingKeys


def words(value: str) -> str:
    value = unicodedata.normalize("NFKC", value).casefold()
    return " ".join(re.findall(r"[^\W_]+", value))


def normalize(name: str) -> str:
    stem = PurePosixPath(name).stem
    stem = re.sub(r"\(\d+\)(?=[\s_.-]*(?:(?:copy|output)[\s_.-]*)*$)", " ", stem, flags=re.I)
    # Doc2Data exports sometimes retain the original study extension before the output suffix.
    stem = re.sub(r"\.(pdf|docx?|tiff?|jpe?g|png)(?=[\s_.-]*(?:output[\s_.-]*)?$)", "", stem, flags=re.I)
    return " ".join(token for token in words(stem).split() if token not in {"output", "copy"}) or words(PurePosixPath(name).stem)


@dataclass
class Hints:
    filenames: set[str]
    identifiers: set[str]


def collect_hints(data: Any, keys: PairingKeys) -> Hints:
    hints = Hints(set(), set())
    filenames = {words(key).replace(" ", "") for key in keys.filenames}
    identifiers = {words(key).replace(" ", "") for key in keys.identifiers}
    pending = [data]
    while pending:
        item = pending.pop()
        if isinstance(item, list):
            pending.extend(item)
        elif isinstance(item, dict):
            for key, value in item.items():
                if isinstance(value, (dict, list)):
                    pending.append(value)
                elif isinstance(value, (str, int)) and not isinstance(value, bool):
                    norm_key = words(key).replace(" ", "")
                    text = str(value).strip()
                    if norm_key in filenames and text:
                        hints.filenames.add(PurePosixPath(text.replace("\\", "/")).name.casefold())
                    if norm_key in identifiers and words(text) not in {"", "na", "n a", "not reported", "unknown"}:
                        hints.identifiers.add(words(text))
    return hints


@dataclass(frozen=True)
class Evidence:
    score: float
    content: str
    confidence: str
    method: str
    weight: int


def candidates(studies: list[tuple[list[str], str]], outputs: list[tuple[list[str], Hints]]
               ) -> list[dict[int, Evidence]]:
    edges: list[dict[int, Evidence]] = [{} for _ in studies]
    aliases: list[str] = []
    owners: list[int] = []
    by_filename: dict[str, set[int]] = defaultdict(set)
    by_word: dict[str, set[int]] = defaultdict(set)
    pages = []
    normalized_studies: dict[str, set[int]] = defaultdict(set)
    for study, (names, text) in enumerate(studies):
        pages.append(" " + words(text) + " ")
        for token in set(pages[-1].split()):
            by_word[token].add(study)
        for name in names:
            by_filename[name.casefold()].add(study)
            if normalized := normalize(name):
                aliases.append(normalized)
                owners.append(study)
                normalized_studies[normalized].add(study)

    normalized_outputs = [{n for name in names if (n := normalize(name))} for names, _ in outputs]
    name_counts: dict[str, int] = defaultdict(int)
    for names in normalized_outputs:
        for name in names:
            name_counts[name] += 1
    base = (len(studies) + 1) * 1001
    for output, (names, hints) in enumerate(outputs):
        scores: dict[int, float] = {}
        output_names = normalized_outputs[output]
        for name in output_names:
            for _, score, index in process.extract_iter(name, aliases, scorer=fuzz.ratio, score_cutoff=90):
                study = owners[index]
                scores[study] = max(scores.get(study, 0), score)
        exact = {study for name in hints.filenames for study in by_filename.get(name, ())}
        confirmed: set[int] = set()
        for identifier in hints.identifiers:
            rarest = min(identifier.split(), key=lambda word: len(by_word.get(word, ())))
            confirmed.update(i for i in by_word.get(rarest, ()) if f" {identifier} " in pages[i])
        for study in sorted(scores.keys() | exact | confirmed):
            score = scores.get(study)
            if score is None:
                score = max((fuzz.ratio(name, normalize(alias)) for name in output_names
                             for alias in studies[study][0]), default=0)
            if study in exact:
                content, method, confidence, rank = "source filename", "source filename", "high", base ** 4
            elif study in confirmed and score >= 90 and not exact:
                content, method, confidence, rank = "confirmed", "name and content", "high", base ** 3
            elif (score == 100 and not hints.filenames and not confirmed and
                  any(name_counts[n] == 1 and normalized_studies[n] == {study} for n in output_names)):
                content, method, confidence, rank = "unconfirmed", "exact name", "high", base ** 2
            elif study in confirmed:
                content, method, confidence, rank = "confirmed", "content", "medium", base
            else:
                content, method, confidence, rank = "unconfirmed", "name", "medium", base
            edges[study][output] = Evidence(score, content, confidence, method, rank + round(score * 10))
    return edges


def best_assignment(edges: list[dict[int, Evidence]]) -> dict[int, int]:
    """Maximum-weight sparse matching by successive alternating paths.

    Adding one study can displace earlier owners. Follow the path with the largest
    net gain, ending at a free output or a study that becomes unpaired.
    """
    owner: dict[int, int] = {}
    chosen: dict[int, int] = {}
    for start in range(len(edges)):
        gain = {start: 0}
        predecessor: dict[int, tuple[int, int]] = {}
        queue = deque([start])
        queued = {start}
        best, end, free_output = 0, start, None
        while queue:
            study = queue.popleft()
            queued.remove(study)
            for output, evidence in edges[study].items():
                candidate = gain[study] + evidence.weight
                previous = owner.get(output)
                if previous is None:
                    if candidate > best:
                        best, end, free_output = candidate, study, output
                    continue
                candidate -= edges[previous][output].weight
                if previous == start or (previous in gain and candidate <= gain[previous]):
                    continue
                gain[previous] = candidate
                predecessor[previous] = (study, output)
                if candidate > best:
                    best, end, free_output = candidate, previous, None
                if previous not in queued:
                    queue.append(previous)
                    queued.add(previous)
        if best == 0:
            continue
        chosen.pop(end, None)
        if free_output is not None:
            chosen[end] = free_output
            owner[free_output] = end
        while end != start:
            end, output = predecessor[end]
            chosen[end] = output
            owner[output] = end
    return chosen
