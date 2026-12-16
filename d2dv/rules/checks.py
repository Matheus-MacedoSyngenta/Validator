"""Per-field evidence, schema shape and within-record checks."""

import re
from collections import Counter, defaultdict
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from d2dv.reading.ocr import MARK
from d2dv.reading.selection import META_KEYS, PAGE_KEYS, QUOTE_KEYS, cited_pages, normalize_value
from .schema import MISSING, Schema, Template, as_schema, combined, empty, permitted, permits_type

Strength = Literal["strong", "weak", "none"]
Result = Literal["final_defect", "sampled_defect", "review"]
NUMBER = r"[+-]?(?:\d+(?:\.\d+)?|\.\d+)(?:e[+-]?\d+)?"
QUALIFIED = re.compile(r"^(?:[<>≤≥]|(?:at (?:or above|or below|least|most)|less than|greater than|"
                       r"more than|below|above)\b)", re.I)
UNIT = r"(?:[%°][\w°/.-]*|[a-zμ]+(?:[/·^][\w.-]+)*)"
SENTINELS = {"not reported", "not applicable", "n/a", "none", "unknown", "composite"}
STRUCTURAL = {"structural_error", "broken_reference", "missing_link", "not_in_allowed_values"}


class Finding(BaseModel):
    model_config = ConfigDict(extra="allow")
    field_path: str
    validation_status: str
    severity: str
    check: str = "rule_based"
    reason: str
    result_class: Result


class FieldProof(BaseModel):
    strength: Strength = "none"
    presence: Literal["present", "empty", "absent"]
    cited_pages: list[int]
    matched_pages: list[int]
    uncertain_pages: list[int]


def path_of(parent: str, key: str) -> str:
    return f"{parent}.{key}" if parent else key


def occurrences(value: str, text: str) -> int:
    # A signed or qualified number must not prove the corresponding unqualified number.
    numeric = re.match(r"[+-]?(?:\d|\.\d)", value)
    left = r"(?<![\w.<>≤≥+\-])" if numeric else (r"(?<![^\W\d_])" if value[0].isalpha() else "")
    right = r"(?!\d|\.\d)" if value[-1].isdigit() else (r"(?![\w])" if value[-1].isalnum() else "")
    return sum(1 for _ in re.finditer(left + re.escape(value) + right, text))


def proof(value: Any, text: str, unit: str = "") -> Strength:
    if isinstance(value, list) and value:
        grades = [proof(v, text, unit) for v in value]
        return "none" if "none" in grades else "weak" if "weak" in grades else "strong"
    if type(value) not in (str, int, float) or empty(value):
        return "none"
    # Normalize the numeric token and its unit together so 4,8 µg/L matches 4.8 ug/L.
    token = normalize_value(str(value))
    if token in SENTINELS:
        return "none"
    count = occurrences(token, text)
    if not count:
        return "none"
    if re.fullmatch(NUMBER, token):
        if unit:
            count_with_unit = occurrences(normalize_value(f"{value} {unit}"), text)
            return "strong" if 0 < count_with_unit <= 2 else "weak"
        return "strong" if ("." in token or "e" in token) and count <= 2 else "weak"
    if re.fullmatch(rf"(?:[<>≤≥]=?)?{NUMBER}\s*{UNIT}", token):
        return "strong" if count <= 2 else "weak"
    return "strong" if len(token) >= 12 else "weak"


def citation(record: dict[str, Any], inherited: set[int], count: int) -> tuple[set[int], list[str]]:
    # Keep invalid endpoints separately; the OCR parser deliberately clips to the PDF.
    raw = {k: v for k, v in record.items() if k.lower() in PAGE_KEYS}
    if not raw:
        for name in ("provenance", "evidence"):
            if isinstance(record.get(name), dict):
                pages, bad = citation(record[name], inherited, count)
                if pages != inherited or bad or any(k.lower() in PAGE_KEYS for k in record[name]):
                    return pages, [path_of(name, k) for k in bad]
        return inherited, []
    pages: set[int] = set()
    bad = []
    for key, value in raw.items():
        pages.update(cited_pages(value, count))
        if empty(value):
            continue
        items = value if isinstance(value, list) else [value]
        for item in items:
            s = re.sub(r"\s*(?:of|/)\s*\d+\s*(?:pages?)?", "", str(item), flags=re.I)
            nums = [int(n) for n in re.findall(r"\d+", s)]
            if not nums or re.match(r"^\s*-\d", s) or any(not 1 <= n <= count for n in nums):
                bad.append(key)
                break
    lower = {k.lower(): v for k, v in raw.items()}
    if "page_start" in lower and "page_end" in lower:
        pages.update(cited_pages(f"{lower['page_start']}-{lower['page_end']}", count))
    return pages, bad


class Checks:
    def __init__(self, pages: list[str], uncertain: list[int], schema: str | None) -> None:
        self.pages = [normalize_value(t.replace(MARK, "")) for t in pages]
        self.uncertain = set(uncertain)
        self.template = Template(schema)
        self.fields: dict[str, FieldProof] = {}
        self.findings: list[Finding] = []
        self._seen: set[tuple[str, str, str]] = set()

    def add(self, path: str, status: str, reason: str, result: Result = "final_defect", **extra: Any) -> None:
        self.add_finding(Finding(field_path=path, validation_status=status, severity=extra.pop("severity", "major"),
                                 reason=reason, result_class=result, **extra))

    def add_finding(self, finding: Finding) -> None:
        key = (finding.field_path, finding.validation_status, finding.reason)
        if key not in self._seen:
            self._seen.add(key)
            self.findings.append(finding)

    def coherence(self, record: dict[str, Any], path: str) -> None:
        for key, value in record.items():
            if empty(value):
                continue
            if key.endswith("_numeric"):
                base = key.removesuffix("_numeric")
            elif key == "numeric" or (key == "value" and type(value) in (float, int)
                                      and ("qualifier" in record or "literal" in record)):
                base = ""
            else:
                continue
            prefix = base + "_" if base else ""
            raw_literal = record.get(prefix + "literal")
            literal = normalize_value(str(raw_literal)) if raw_literal is not None else ""
            qualifier = str(record.get(prefix + "qualifier") or "").strip()
            field_path = path_of(path, key)
            if QUALIFIED.match(literal) or QUALIFIED.match(qualifier):
                self.add(field_path, "qualified_numeric", "A qualified result requires an empty numeric field.")
                continue
            match = re.fullmatch(rf"({NUMBER})(?:\s*{UNIT})?", literal)
            number = normalize_value(str(value))
            if match and (not re.fullmatch(NUMBER, number) or Decimal(number) != Decimal(match[1])):
                self.add(field_path, "numeric_literal_mismatch", "The numeric value disagrees with its literal.")

    def leaf(self, path: str, key: str, value: Any, pages: set[int], unit: str, reported: bool) -> None:
        uncertain = sorted(pages & self.uncertain)
        grades = {p: proof(value, self.pages[p-1], unit) for p in pages if p not in self.uncertain}
        matched = sorted(p for p, grade in grades.items() if grade != "none")
        presence = "absent" if value is MISSING else "empty" if empty(value) else "present"
        strength = "strong" if "strong" in grades.values() else "weak" if matched else "none"
        metadata = key in META_KEYS - QUOTE_KEYS or key.endswith(("_id", "_ids"))
        if metadata and strength == "strong":
            strength = "weak"
        self.fields[path] = FieldProof(strength="none" if uncertain else strength, presence=presence,
                                       cited_pages=sorted(pages), matched_pages=matched, uncertain_pages=uncertain)
        if uncertain:
            self.add(path, "uncertain_page", "A cited page could not be read reliably.", "review")
        elif (pages and not matched and reported and presence == "present" and not metadata
              and key not in QUOTE_KEYS and type(value) in (int, float, str, list)
              and str(value).lower().strip() not in SENTINELS):
            self.add(path, "value_not_on_page", "Value not found on the cited pages.", "sampled_defect")

    def walk(self, value: Any, path: str, schema: Schema, pages: set[int], *, key: str = "",
             unit: str = "", reported: bool = True, absent_ancestors: frozenset[int] = frozenset()) -> None:
        parts = list(self.template.parts(schema, value))
        required = {k for s in parts for k in s.get("required", [])}
        props: dict[str, list[Schema]] = defaultdict(list)
        for s in parts:
            for k, child in s.get("properties", {}).items():
                props[k].append(as_schema(child))
            if value is MISSING:
                continue
            if not permits_type(s, value) or s.get("invalid_alternative"):
                self.add(path, "structural_error", "Value does not match the schema type or alternatives.")
            if "enum" in s and not empty(value) and not permitted(s["enum"], value):
                self.add(path, "not_in_allowed_values", "Value is outside the allowed schema vocabulary.")
            if "const" in s and not permitted([s["const"]], value):
                self.add(path, "structural_error", "Value differs from the schema constant.")
            if isinstance(value, dict) and s.get("additionalProperties") is False:
                for k in value.keys() - s.get("properties", {}).keys():
                    self.add(path_of(path, k), "structural_error", "Additional field is not allowed by the schema.")

        items = [as_schema(s["items"]) for s in parts if isinstance(s.get("items"), (dict, bool))]
        structured_items = any("properties" in s for item in items for s in self.template.parts(item, MISSING))
        if isinstance(value, dict):
            pages, bad = citation(value, pages, len(self.pages))
            for k in bad:
                self.add(path_of(path, k), "evidence_mismatch", "Citation includes an invalid PDF page.", "sampled_defect")
            reported = value.get("evidence_status", "Reported" if reported else "") == "Reported"
            self.coherence(value, path)
            for k in required:
                if empty(value.get(k, MISSING)):
                    child = combined(props.get(k, []))
                    block = any(s.get("type") in ("object", "array") or "properties" in s or "items" in s
                                for s in self.template.parts(child, MISSING))
                    self.add(path_of(path, k), "required_block_missing" if block else "required_field_empty",
                             "Required block is empty or absent." if block else "Required field is empty or absent.")
        if value is MISSING:
            tokens = {id(s) for s in parts if "$ref" not in s}
            if tokens & absent_ancestors:
                self.leaf(path, key, value, pages, unit, reported)
                return
            absent_ancestors = absent_ancestors | tokens
        if isinstance(value, dict) or (empty(value) and props):
            record = value if isinstance(value, dict) else {}
            for k in dict.fromkeys([*record, *props, *sorted(required)]):
                prefix = k.removesuffix("_numeric").removesuffix("_literal")
                sibling = record.get(prefix + "_unit") if prefix != k else record.get("unit") if k in ("value", "numeric", "literal") else None
                self.walk(record.get(k, MISSING), path_of(path, k), combined(props.get(k, [])), pages,
                          key=k.lower(), unit=sibling if isinstance(sibling, str) else "", reported=reported,
                          absent_ancestors=absent_ancestors)
            if record or props or required:
                return
        if isinstance(value, list) and any(isinstance(v, (list, dict)) for v in value):
            used = set()
            for i, element in enumerate(value):
                first = next(iter(element), "") if isinstance(element, dict) else ""
                label = element[first] if first.lower().endswith("_id") and isinstance(element[first], str) and element[first] else str(i)
                if label in used:
                    label = f"{label}~{i}"
                used.add(label)
                self.walk(element, f"{path}[{label}]", combined(items), pages, key=key, reported=reported)
            return
        if empty(value) and structured_items:
            self.walk(MISSING, path + "[]", combined(items), pages, reported=reported, absent_ancestors=absent_ancestors)
            return
        if isinstance(value, list) and items:
            for i, element in enumerate(value):
                if not self.template.matches(combined(items), element, frozenset()):
                    self.add(f"{path}[{i}]", "structural_error", "List item does not satisfy its schema.")
        self.leaf(path, key, value, pages, unit, reported)

    def evaluate(self, stage1: dict[str, Any], field_findings: list[dict[str, Any]]) -> None:
        data = stage1["d2d"]
        if isinstance(data, list) and len(data) == 1:
            data = data[0]
        schema = self.template.root
        if isinstance(data, dict) and isinstance(data.get("response"), (dict, list)):
            data = data["response"]
            schema = schema.get("properties", {}).get("response", schema)
        self.walk(data, "", schema, set())
        for raw in [*stage1["stage1_findings"], *field_findings]:
            status = raw["validation_status"]
            field = self.fields.get(raw["field_path"])
            internal = (status in STRUCTURAL or status == "incorrect_value" or
                        status == "incomplete_extraction" and raw["reason"].startswith("Literal "))
            result: Result = "final_defect" if internal else "sampled_defect"
            if not internal:
                if field and field.uncertain_pages:
                    result = "review"
                elif field is None and any(f.uncertain_pages for p, f in self.fields.items()
                                           if p.startswith(raw["field_path"] + ".")):
                    result = "review"
            self.add_finding(Finding(**raw, result_class=result))

    def counts(self) -> dict[str, int]:
        totals = Counter(f.strength for f in self.fields.values())
        return {level: totals[level] for level in ("strong", "weak", "none")}
