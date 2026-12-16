"""Stream batch tables to Excel, including continuations above the worksheet row limit."""
import json
import re
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.formatting.rule import FormulaRule
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet._write_only import WriteOnlyWorksheet

from .aggregate import Row

COUNTS = ["studies", "values", "correct", "defect", "review", "not_extracted", "not_applicable", "accuracy_pct"]
EVIDENCE = ["study", "record", "field", "outcome", "critical", "reason", "explanation", "proof_type",
            "d2d_value", "pdf_value", "page", "quote"]
LIMIT = 1048576


def cell_value(value: Any) -> Any:
    if isinstance(value, (dict, list)):
        value = json.dumps(value, ensure_ascii=False)
    if isinstance(value, str):
        return re.sub(r"[\x00-\x08\x0b-\x0c\x0e-\x1f\ufffe\uffff]", " ", value)
    return value


def table(book: Workbook, title: str, columns: list[str], records: Iterable[Row]) -> None:
    pct_columns = [get_column_letter(i) for i, k in enumerate(columns, 1) if k.endswith("_pct")]

    def start(part: int) -> WriteOnlyWorksheet:
        sheet = book.create_sheet(title if part == 1 else f"{title} {part}")
        sheet.freeze_panes = "A2"
        header = []
        for i, key in enumerate(columns, 1):
            sheet.column_dimensions[get_column_letter(i)].width = min(48, max(14, len(key)+3))
            cell = WriteOnlyCell(sheet, value=key.replace("_pct", " %").replace("_", " ").title())
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="284F62")
            header.append(cell)
        sheet.append(header)
        return sheet

    def finish(sheet: WriteOnlyWorksheet, size: int) -> None:
        sheet.auto_filter.ref = f"A1:{get_column_letter(len(columns))}{size}"
        if size < 2:
            return
        for col in pct_columns:
            for symbol, value, color in [(">=", "0.95", "B8DABA"), (">=", "0.80", "FFE49A"),
                                         ("<", "0.80", "FAC5C5")]:
                # A blank accuracy means there were no applicable observations.
                rule = FormulaRule(formula=[f"AND(ISNUMBER({col}2),{col}2{symbol}{value})"],
                                   fill=PatternFill("solid", fgColor=color), stopIfTrue=True)
                sheet.conditional_formatting.add(f"{col}2:{col}{size}", rule)

    part, size = 1, 1
    sheet = start(part)
    for record in records:
        if size == LIMIT:
            finish(sheet, size)
            part, size = part+1, 1
            sheet = start(part)
        cells = []
        for key in columns:
            value = record.get(key)
            if key == "narrative" and value:
                value = value["text"] or value["status"]
            elif key == "top_reasons" and value:
                value = "\n".join(f"{r['reason']} ({r['count']})" for r in value)
            elif key == "examples" and value:
                value = "\n".join(f"{r['study']} | {r['field']} | D2D {cell_value(r['d2d_value'])} | "
                                  f"PDF {cell_value(r['pdf_value'])} | page {r['page']}" for r in value)
            value = cell_value(value)
            cell = WriteOnlyCell(sheet, value=value)
            if isinstance(value, str):
                cell.data_type = "s"  # Study text beginning with "=" is literal data.
            if key.endswith("_pct") and value is not None:
                cell.value = value / 100
                cell.number_format = "0.0%"
            cells.append(cell)
        sheet.append(cells)
        size += 1
    finish(sheet, size)


def workbook(path: Path, summary: Row, studies: list[Row], errors: Iterable[Row], queue: Iterable[Row],
             manifest: list[Row], run: Row, marks: dict[tuple[str, str], Row] | None = None) -> None:
    review_columns = ["mark", "reviewer", "role", "note", "reviewed_at"]
    def assessed(rows: Iterable[Row]) -> Iterable[Row]:
        for row in rows:
            yield {**row, **(marks or {}).get((row["study"], row["field"]), {})}
    book = Workbook(write_only=True)
    try:
        table(book, "Summary by group", ["group", *COUNTS, "top_reasons", "examples", "narrative"], summary["by_group"])
        table(book, "Summary by field", ["number", "group", "field", *COUNTS, "top_reasons", "examples"],
              summary["by_field"])
        table(book, "Studies", ["study", "original_name", "original_sha256", "decision", "reason",
              "accuracy_pct", "values", "correct", "defect", "review", "not_extracted", "not_applicable",
              "cost_usd", "unpriced_calls", "report", "narrative"], studies)
        table(book, "Errors with evidence", [*EVIDENCE, *review_columns], assessed(errors))
        table(book, "Review queue", ["priority", *EVIDENCE, *review_columns], assessed(queue))
        table(book, "Manifest", list(manifest[0]), manifest)
        table(book, "Run info", ["key", "value"], (dict(key=k, value=v) for k, v in run.items()))
        book.save(path)
    finally:
        book.close()
