"""Read identification pages and convert copies of scan or Word files locally."""

import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

import pymupdf

WORD_EXPORT = """
$ErrorActionPreference = 'Stop'
$word = New-Object -ComObject Word.Application
$updateLinks = $word.Options.UpdateLinksAtOpen
try {
    $word.Visible = $false
    $word.DisplayAlerts = 0
    $word.AutomationSecurity = 3
    $word.Options.UpdateLinksAtOpen = $false
    $doc = $word.Documents.Open($env:D2DV_WORD_INPUT, $false, $true)
    try { $doc.ExportAsFixedFormat($env:D2DV_WORD_OUTPUT, 17) }
    finally { $doc.Close(0) }
} finally {
    $word.Options.UpdateLinksAtOpen = $updateLinks
    $word.Quit()
}
"""


def convert_word(source: Path, target: Path) -> None:
    env = os.environ.copy()
    with TemporaryDirectory(dir=target.parent) as profile:
        if os.name == "nt":
            env.update(D2DV_WORD_INPUT=str(source.resolve()), D2DV_WORD_OUTPUT=str(target.resolve()))
            cmd = ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", WORD_EXPORT]
        else:
            cmd = ["soffice", f"-env:UserInstallation={Path(profile).resolve().as_uri()}",
                   "--headless", "--convert-to", "pdf", "--outdir", str(target.parent), str(source)]
        subprocess.run(cmd, check=True, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       stdin=subprocess.DEVNULL, timeout=120)
    if not target.is_file():
        raise OSError("Word conversion produced no PDF")


def study_pdf(source: Path) -> tuple[Path, str]:
    suffix = source.suffix.lower()
    target = source.with_suffix(".pdf")
    if suffix in {".doc", ".docx"}:
        convert_word(source, target)
    elif suffix != ".pdf":
        with pymupdf.open(source) as image:
            target.write_bytes(image.convert_to_pdf())
    with pymupdf.open(target) as document:
        if not document.is_pdf or document.needs_pass or not len(document):
            raise ValueError("Unreadable PDF")
        text = " ".join(document[i].get_text() for i in range(min(3, len(document))))
    return target, text
