"""Page citations, text quality and evidence checks for OCR selection."""

import re
import unicodedata
from collections.abc import Iterator
from typing import Any

PAGE_KEYS = {"pdf_page", "page", "pages", "page_number", "source_page", "page_start", "page_end"}
QUOTE_KEYS = {"exact_evidence", "source_text", "evidence_text", "evidence_quote", "supporting_text", "quote", "verbatim_text"}
META_KEYS = PAGE_KEYS | QUOTE_KEYS | {"evidence_status", "source_location", "source_representation",
                                     "section", "table_or_figure", "id", "provenance", "evidence"}
BAD = re.compile(r"\(cid:\d+\)|[\ufffd\ue000-\uf8ff\x00-\x08\x0e-\x1f]")


def cited_pages(value: Any, count: int) -> set[int]:
    if isinstance(value, list):
        return {p for item in value for p in cited_pages(item, count)}
    text = re.sub(r"\s*(?:of|/)\s*\d+\s*(?:pages?)?", "", str(value), flags=re.I)
    result = set()
    for part in re.split(r"[;,&]|\band\b", text, flags=re.I):
        match = re.search(r"(\d+)(?:\s*(?:[–—-]|to)\s*(\d+))?", part, re.I)
        if match:
            first = int(match[1])
            result.update(range(max(1, first), min(count, int(match[2] or first)) + 1))
    return result


def unreadable(text: str) -> bool:
    s = " ".join(text.split())
    if len(s) < 80:
        return False
    tokens = s.split()
    if len(BAD.findall(s)) / len(s) > 0.03 or len(s) / len(tokens) > 25:
        return True
    singles = sum(bool(re.fullmatch("[A-Za-zÀ-ÿ]", token)) for token in tokens)
    if len(tokens) >= 40 and singles / len(tokens) > 0.45:
        return True
    words = [t for t in tokens if re.fullmatch("[A-Za-zÀ-ÿ]{4,}", t)]
    return len(words) >= 20 and sum(not re.search("[aeiouyà-öù-ü]", w, re.I) for w in words) / len(words) > 0.3


def normalize(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).lower().split())


def normalize_value(text: str) -> str:
    text = normalize(text).replace("μ", "u")
    text = re.sub(r"(?<=\d),(?=\d)", ".", text)
    text = re.sub(r"[−–—‐‑]", "-", text)
    text = re.sub(r"\s*([/<>≤≥°%-])\s*", r"\1", text)
    return re.sub(r"(?<=\d)\s+(?=[a-z])", "", text)


def value_found(value: str, page_text: str) -> bool:
    # Numeric boundaries prevent e.g. 4.8 from matching 14.8, 4.80 or 0.4.8.
    left = r"(?<![\d.])" if value[0].isdigit() else r"(?<![a-z])"
    right = r"(?!\d|\.\d)" if value[-1].isdigit() else r"(?![a-z])"
    return re.search(left + re.escape(value) + right, page_text) is not None


def record_values(record: dict[str, Any]) -> Iterator[str]:
    for key, item in record.items():
        if key.lower() in META_KEYS or key.lower().endswith("_id"):
            continue
        if isinstance(item, dict):
            if not (PAGE_KEYS | {"provenance", "evidence"}).intersection(k.lower() for k in item):
                yield from record_values(item)
        elif isinstance(item, list):
            for value in item:
                yield from record_values({"item": value})
        elif isinstance(item, (str, int, float)) and not isinstance(item, bool):
            yield str(item)


def citations(data: Any, count: int) -> Iterator[tuple[set[int], list[str], list[str]]]:
    if isinstance(data, list):
        for child in data:
            yield from citations(child, count)
    if not isinstance(data, dict):
        return
    fields = {k.lower(): v for k, v in data.items()}
    evidence = fields
    for key in ("provenance", "evidence"):
        if isinstance(fields.get(key), dict) and not PAGE_KEYS.intersection(fields):
            evidence = {k.lower(): v for k, v in fields[key].items()}
            break
    pages = set()
    if "page_start" in evidence and "page_end" in evidence:
        pages.update(cited_pages(f"{evidence['page_start']}-{evidence['page_end']}", count))
    for key in PAGE_KEYS.intersection(evidence):
        pages.update(cited_pages(evidence[key], count))
    if pages and evidence.get("evidence_status", fields.get("evidence_status", "Reported")) == "Reported":
        quote = next((v for k, v in evidence.items() if k in QUOTE_KEYS and isinstance(v, str) and v.strip()), "")
        pieces = [normalize(p) for p in re.split(r"\||\n|\.\.\.|…", quote) if p.strip()]
        values = {normalize_value(v) for v in record_values(data)}
        yield pages, pieces, sorted(values - {"", "not reported", "not applicable", "n/a"})
    for value in data.values():
        yield from citations(value, count)


def evidence_triggers(texts: list[str], data: Any) -> list[set[str]]:
    quotes = [normalize(t) for t in texts]
    values = [normalize_value(t) for t in texts]
    triggers: list[set[str]] = [set() for _ in texts]
    if isinstance(data, dict):
        data = data.get("response", data)
    for pages, pieces, claims in citations(data, len(texts)):
        for n in pages:
            if any(piece not in quotes[n-1] for piece in pieces):
                triggers[n-1].add("quote_not_in_text")
            if any(not value_found(value, values[n-1]) for value in claims):
                triggers[n-1].add("value_not_in_text")
                if re.search(r"\btable\b", quotes[n-1]) and len(re.findall(r"\d+(?:[.,]\d+)?", texts[n-1])) >= 8:
                    triggers[n-1].add("scrambled_table")
    return triggers
