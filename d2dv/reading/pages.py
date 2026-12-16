"""PDF text layers, page orientation and targeted PNG rendering."""

import math
from collections import Counter
from typing import Any, Literal

import pymupdf
from pydantic import BaseModel, Field

from d2dv.config.settings import OCR
from .selection import evidence_triggers, unreadable


class Page(BaseModel):
    n: int
    text: str
    source: Literal["text", "ocr", "both"] = "text"
    triggers: list[str] = Field(default_factory=list)
    uncertain: bool = False
    rotation_correction: int = 0
    ocr_error: str | None = None


def extract(doc: pymupdf.Document, data: Any, config: OCR) -> list[Page]:
    pages = []
    for page in doc:
        text = page.get_text()
        row = Page(n=page.number + 1, text=text)
        if sum(char.isalnum() for char in text) < config.min_chars:
            row.triggers.append("scanned")
        if unreadable(text):
            row.triggers.append("unreadable_text")
        # Image boxes and text directions use the unrotated PDF coordinate system.
        bounds = page.rect * page.derotation_matrix
        area = max(bounds.get_area(), 1)
        coverage = max(((pymupdf.Rect(img["bbox"]) & bounds).get_area() / area
                        for img in page.get_image_info()), default=0)
        if coverage * 100 > config.image_area_pct:
            row.triggers.append("large_image")
        if coverage >= 0.9 and text.strip():
            row.triggers.append("scanner_text_layer")
        directions: Counter[int] = Counter()
        blocks = page.get_text("dict", flags=pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES)["blocks"]
        for block in blocks:
            for line in block.get("lines", []):
                angle = math.degrees(math.atan2(line["dir"][1], line["dir"][0]))
                directions[round(angle / 90) * 90] += sum(len(span["text"].strip()) for span in line["spans"])
        if directions and directions.total():
            dominant = directions.most_common(1)[0][0]
            row.rotation_correction = (-(dominant + page.rotation)) % 360
        pages.append(row)
    for row, evidence in zip(pages, evidence_triggers([p.text for p in pages], data), strict=True):
        row.triggers.extend(sorted(evidence))
    return pages


def render(doc: pymupdf.Document, page: Page, dpi: int) -> bytes:
    scale = dpi / 72
    matrix = pymupdf.Matrix(scale, scale).prerotate(page.rotation_correction)
    return doc[page.n - 1].get_pixmap(matrix=matrix, colorspace=pymupdf.csRGB, alpha=False).tobytes("png")
