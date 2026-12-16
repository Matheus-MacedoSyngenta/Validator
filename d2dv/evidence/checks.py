"""Resolve preliminary verdicts against PDF evidence and deterministic findings."""
import json
import re
import unicodedata
from collections import defaultdict
from typing import Any, Literal

from pydantic import BaseModel
from rapidfuzz import fuzz

from d2dv.ai.stage import Verdict
from d2dv.reading.ocr import MARK
from d2dv.rules.checks import FieldProof, Finding

Outcome = Literal["correct", "defect", "review", "not_applicable", "not_extracted"]
Proof = Literal["code", "ai_quote_verified", "two_models", "one_model", "none"]
DEFECTS = {"incorrect_value", "incomplete_extraction", "missing_extraction", "wrong_mapping",
           "unsupported_value", "evidence_mismatch"}


def normalize(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def contains(text: str, value: str) -> bool:
    # A digit inside a different number, or a fragment of a word, cannot establish a value.
    left = r"(?<![\w.,+\-<>≤≥])" if value[:1].isdigit() else r"(?<!\w)" if value[:1].isalnum() else ""
    right = r"(?!\w|[.,]\d)" if value[-1:].isdigit() else r"(?!\w)" if value[-1:].isalnum() else ""
    return bool(value and re.search(left + re.escape(value) + right, text))


class Pages:
    def __init__(self, texts: list[str], ocr: list[int], uncertain: list[int], threshold: float) -> None:
        self.texts = {i: normalize(t.replace(MARK, "")).replace(" | ", " ") for i, t in enumerate(texts, 1)}
        self.ocr = set(ocr)
        self.uncertain = set(uncertain)
        self.threshold = threshold

    def find(self, quote_text: str, cited_page: int | None, pdf_value: str | None = None) -> int | None:
        quote = normalize(re.sub(r"\s*\|\s*", " ", quote_text))
        if not quote:
            return None
        ordered = list(self.texts)
        if cited_page in ordered:
            ordered.remove(cited_page)
            ordered.insert(0, cited_page)
        for page in ordered:
            if contains(self.texts[page], quote):
                return page
        for page in ordered:
            text = self.texts[page]
            if page not in self.ocr or len(quote) < 12 or len(text) < len(quote):
                continue
            match = fuzz.partial_ratio_alignment(quote, text, score_cutoff=self.threshold)
            if match and match.dest_end - match.dest_start >= len(quote) * self.threshold / 100:
                snippet = text[match.dest_start:match.dest_end]
                if pdf_value and not contains(snippet, normalize(pdf_value)):
                    continue
                return page
        return None


class FieldResult(BaseModel):
    field_path: str
    record_family: str
    d2d_value: Any
    critical: bool
    outcome: Outcome = "review"
    proof_type: Proof = "none"
    severity: str = "review"
    checked_by: Literal["ai", "rule"]
    explanation: str = ""
    decision_basis: str = ""
    ai_status: str | None = None
    pdf_quote: str | None = None
    pdf_value: str | None = None
    pdf_page: int | None = None
    quote_verified: bool = False
    first_opinion: Verdict | None = None
    second_opinion: Verdict | None = None
    human_sample: bool = False

    def resolve(self, outcome: Outcome, proof: Proof, reason: str) -> "FieldResult":
        self.outcome, self.proof_type, self.decision_basis = outcome, proof, reason
        self.severity = ("critical" if self.critical else "major") if outcome == "defect" else (
            "review" if outcome == "review" else "none")
        return self


def verify(row: FieldResult, verdict: Verdict, proof: FieldProof, pages: Pages) -> FieldResult:
    row.explanation = verdict.explanation
    row.ai_status, row.pdf_value, row.pdf_quote = verdict.status, verdict.pdf_value, verdict.pdf_quote
    found = pages.find(verdict.pdf_quote, verdict.pdf_page, verdict.pdf_value)
    row.quote_verified = found is not None
    row.pdf_page = found or verdict.pdf_page
    if proof.uncertain_pages or row.pdf_page in pages.uncertain or verdict.pdf_page in pages.uncertain:
        return row.resolve("review", "none", "The relevant page could not be read reliably.")
    if verdict.pdf_value and not contains(normalize(verdict.pdf_quote), normalize(verdict.pdf_value)):
        return row.resolve("review", "none", "The reported PDF value is missing from the quote.")
    if verdict.status in {"unverifiable", "conflicting_pdf_evidence"}:
        return row.resolve("review", "none", "The model could not establish a consistent result.")
    if found is None:
        return row.resolve("review", "none", "The supporting quote was not verified in the PDF.")
    if verdict.status in DEFECTS:
        return row.resolve("defect", "ai_quote_verified", "The model identified a defect with verified PDF evidence.")
    if verdict.status == "not_applicable":
        if proof.presence == "present":
            return row.resolve("review", "none", "The field contains a value despite the inapplicable verdict.")
        return row.resolve("not_applicable", "ai_quote_verified", "The verified evidence supports inapplicability.")
    if proof.presence == "absent":
        return row.resolve("not_extracted", "ai_quote_verified", "The field is absent and the model verified the omission.")
    return row.resolve("correct", "ai_quote_verified", "The supporting quote was verified in the PDF.")


def reconcile(row: FieldResult, proof: FieldProof, findings: list[Finding], audited: dict[str, Any],
              pages: Pages) -> FieldResult:
    verdict = row.first_opinion
    if verdict:
        verify(row, verdict, proof, pages)
    basis = audited.get("decision_basis", audited.get("basis", ""))
    definite = next((f for f in findings if f.result_class == "final_defect"), None)
    sampled = next((f for f in findings if f.result_class == "sampled_defect"), None)
    issue = definite or sampled
    if issue and (definite or not proof.uncertain_pages):
        row.checked_by = "rule"
        row.explanation = issue.reason
        row.ai_status = issue.validation_status
        row.human_sample = not definite
        return row.resolve("defect", "code", "Deterministic rule finding.")
    if proof.uncertain_pages or row.pdf_page in pages.uncertain or any(f.result_class == "review" for f in findings):
        return row.resolve("review", "none", "The relevant page could not be read reliably.")
    if audited.get("final_result") == "confirmed_defect" and (
        audited.get("checked_by") == "rule" or "overrides the AI" in basis):
        row.checked_by = "rule"
        row.explanation = audited.get("explanation", basis)
        row.ai_status = audited.get("ai_status")
        return row.resolve("defect", "code", basis)
    if (audited.get("checked_by") == "rule" and audited.get("final_result") == "confirmed_correct"
            and (not verdict or verdict.status in {"correct", "unverifiable"})
            and basis in {"Rule: own ID", "Rule: evidence quote", "Rule: completion control"}):
        row.checked_by = "rule"
        row.pdf_page, row.pdf_quote = audited.get("pdf_page"), audited.get("pdf_quote")
        if row.pdf_page in pages.uncertain:
            return row.resolve("review", "none", "The cited page could not be read reliably.")
        row.pdf_value = None
        row.quote_verified = False
        if basis == "Rule: evidence quote":
            # The legacy matcher can also accept fragments spread across several pages.
            # Require a matching page under the configured OCR threshold for final proof.
            row.pdf_page = pages.find(str(row.pdf_quote or ""), row.pdf_page)
            if row.pdf_page is None or row.pdf_page in pages.uncertain:
                return row.resolve("review", "none", "The extraction's quote lacks reliable page evidence.")
            row.quote_verified = True
        row.explanation = audited.get("explanation", basis)
        return row.resolve("correct", "code", basis)
    if audited.get("final_result") == "not_applicable" and (
        audited.get("checked_by") == "rule" or "process field" in basis.lower()
        or str(audited.get("reason", "")).startswith("File or run information")):
        row.checked_by = "rule"
        row.explanation = audited.get("reason", basis)
        return row.resolve("not_applicable", "code", row.explanation)
    if "Possible OCR reading difference" in basis:
        return row.resolve("review", "none", basis)
    if not verdict:
        if proof.strength == "strong":
            row.pdf_page = next(iter(proof.matched_pages), None)
            row.explanation = "The value has strong evidence on its cited page."
            return row.resolve("correct", "code", row.explanation)
        return row.resolve("review", "none", "No verified field verdict is available.")
    return row


def consistency(rows: list[FieldResult], proofs: dict[str, FieldProof]) -> None:
    groups: dict[tuple, list[FieldResult]] = defaultdict(list)
    for row in rows:
        if row.proof_type == "ai_quote_verified" and row.outcome in {"correct", "defect"}:
            family = re.sub(r"\[[^\]]*\]", "[]", row.field_path)
            cited = tuple(proofs[row.field_path].cited_pages) or (row.pdf_page,)
            groups[family, json.dumps(row.d2d_value, sort_keys=True), cited].append(row)
    for group in groups.values():
        defects = sum(r.outcome == "defect" for r in group)
        correct = len(group) - defects
        if not defects or not correct:
            continue
        minority = min(defects, correct) < .2 * len(group)
        for row in group:
            if not minority or (row.outcome == "defect") == (defects < correct):
                row.resolve("review", "none", "The model judged the same value inconsistently in comparable records.")


def decision(rows: list[FieldResult], required_block_missing: bool, threshold: float) -> str:
    if required_block_missing or any(r.critical and r.outcome == "defect" for r in rows):
        return "FAIL"
    issues = sum(not r.critical and r.outcome in {"defect", "review"} for r in rows)
    if any(r.critical and r.outcome == "review" for r in rows) or issues * 100 > threshold * len(rows):
        return "REVIEW"
    return "PASS"
