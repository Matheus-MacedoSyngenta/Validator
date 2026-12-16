# D2D Batch Validator

Validates Doc2Data outputs against their study PDFs, for 1 to 3,000 studies per run. Design: docs/DESIGN.md. Rules for coding agents: AGENTS.md. Audited logic from the n8n validator: reference/. Build plan: prompts_for_codex/ (phases 0–9).

## Cloud pilot

The Render Blueprint runs the web page and batch engine on a Free web service. Anyone with its URL can view, review and run batches using the corporate Portkey account. Use fictitious studies and download results during the session. Local batch history can be lost when the service sleeps or restarts. [Deployment and first test](HOSTING.md#cloud-pilot-on-render)

## Windows setup

Open PowerShell in the project directory containing `pyproject.toml`. Use Python 3.12 or 3.13, Node.js 20 or later, and Git for Windows. The following commands select Python 3.12 and use the environment's executables directly, so PowerShell activation is optional.

```powershell
git init
node -v
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\pytest.exe -q
```

For Python 3.13, use `py -3.13 -m venv .venv` in the third line. If PyMuPDF or another dependency has no matching wheel on a newer Python, use Python 3.12. To keep an existing environment while building its replacement, rename it first in a fresh PowerShell session:

```powershell
Rename-Item -LiteralPath .venv -NewName ('.venv-backup-' + (Get-Date -Format yyyyMMddHHmmss))
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\pytest.exe -q
```

Package installation requires access to the approved package index or a local wheel directory containing setuptools and the project dependencies. For an offline installation, supply its path with `--no-index --find-links <directory>` on the pip install command.

For a temporary test from another device, forward one private port with VS Code and start the isolated remote pilot. [Private test instructions](HOSTING.md#temporary-private-test-with-vs-code)

## Local batch workspace

From the project directory, start the pilot with `d2dv serve` (PowerShell: `.\.venv\Scripts\d2dv.exe serve`). It opens http://127.0.0.1:8000 in your browser. Use `--port` to change the port and `--batches` to select a batch directory. Ctrl+C stops the local server.

In **New batch**, add study reports and D2D outputs to their separate lists in corresponding order and attach one schema for the batch. You can add more files or remove individual selections. Open **Check file pairs**, drag outputs into position or use the arrow buttons, and tick **Include** on each row to validate. A unique matching filename can preselect a pair. ZIP and folder imports also propose pairs using filenames and study identifiers. Choose **Approve selected pairs**, then **Run batch**. **Summary** shows group and field results. **Detailed** provides study reports, downloads, and assessments. Progress refreshes every five seconds.

For a SharePoint batch, download the folder containing the study reports and D2D outputs. Choose **ZIP archives** in **Study sources**, drop the downloaded ZIP and attach the extraction schema.

The local pilot has no login. The browser remembers the reviewer name and self-selected role. SQLite stores the assessment history separately from the validator results. A specialist resolves a pending critical-field challenge. The false-error rate is the number of active “Validator wrong” assessments divided by active “Validator wrong” plus “Error confirmed” assessments. Undo restores the preceding assessment. Hosting and SSO are covered in Phase 9.

The browser acceptance test uses Playwright Core when the Node module is available. It can also drive the installed Edge or Chromium directly. Both run the same fictitious upload, approval, validation, review and download-viewer flow.

## Check the gateway

The pilot uses GPT-6.2 Sol for validation and Gemini 3.5 Flash for OCR. Their Portkey model slugs are in `config/settings.yaml`. An empty second-opinion slug uses the fallback in design section 16. Percentages in settings use a 0–100 scale. The initial batch cap is USD 100 and can be adjusted for the pilot.

The client reads `PORTKEY_API_KEY` from the current environment or the project directory's local `.env` when launched there. To supply a key interactively for this PowerShell session if needed:

```powershell
if (-not $env:PORTKEY_API_KEY) {
    $gatewayCredential = Get-Credential -UserName Portkey -Message 'Enter your Portkey API key in the password field'
    $env:PORTKEY_API_KEY = $gatewayCredential.GetNetworkCredential().Password
    Remove-Variable gatewayCredential
}
.\.venv\Scripts\d2dv.exe doctor
```

Doctor checks the configuration, key presence and Node version, then sends “Reply with OK” to the configured validator model. A successful run prints the latency and prompt/completion token counts and exits with status 0. The automated tests mock gateway traffic.


## Running the batch engine

After approving the manifest, run the batch in the foreground. Replace BATCH_ID with the ID printed by the create command.

```powershell
.\.venv\Scripts\d2dv.exe batch run BATCH_ID
.\.venv\Scripts\d2dv.exe batch status BATCH_ID
```

Use a second PowerShell window in the project directory for `batch pause BATCH_ID` or `batch cancel BATCH_ID`. Pause lets in-flight stages finish. Use `batch resume BATCH_ID` after a pause, or `batch run BATCH_ID` after an interruption. Increase the configured batch cap before resuming a budget pause. To rerun a failed study, use `batch retry BATCH_ID --study STY0007`. Cancellation is terminal for that batch.

Phase 3 reads study PDFs and uses the configured OCR model for questionable pages. Phase 4 runs the audited Node.js checks and writes structural findings, evidence findings and per-field proof strength to `work/STYxxxx/rules.json`. The following stages verify selected fields, check the supporting evidence, and publish study and batch reports. Status reports recorded costs in USD and counts calls for which the gateway omitted the price.

Each study's `work/STYxxxx/read_pdf.json` contains page text, OCR triggers, sources, uncertain pages and usage. The same reading is available as `pages.json`. A new run retries unresolved pages and reuses successful OCR from the shared batch cache.

To compare the configured OCR and validator models as OCR readers on the fictitious scanned kit, run `.\.venv\Scripts\python.exe .\scripts\compare_kit_ocr.py` from the project directory. It creates two approved kit batches and uses the company Portkey gateway.

## Read the results

Start in **Summary** for counts of PASS, REVIEW, FAIL and studies that could not be processed. Look at field groups with low accuracy, then open their examples. The displayed field accuracy is correct / (correct + defect + review). Read the separate not-extracted and not-applicable counts alongside it. A low group score can point to a D2D extraction prompt that needs work.

In **Detailed**, open a study, then select a defect or review field. Check its cited page, the quote and both values before recording an assessment. Use **Needs specialist** for unresolved assessments. The scientific result and the dated review history can be inspected independently. For an offline copy, download the Excel workbook or the study report. The organized D2D JSON preserves the original values.

Batch files are under `batches/<id>/`. The initial proposals are in `manifest.csv`. When a reviewer changes an assignment, `approval.json` identifies the final `pairings/<reviewed_manifest_sha256>/manifest.csv` and its output copies. File pairs and the Excel Manifest sheet show the approved version. Study and batch JSON files are in `reports/`, the workbook is in `exports/`, and `work/STYxxxx/` contains each study's intermediate artifacts.

### First manual check with one fictitious study

From the project directory, prepare two matching filenames and open the local interface. Keep the PowerShell window open while using the app.

```powershell
$kitInput = Join-Path ([System.IO.Path]::GetTempPath()) ('d2dv-kit-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $kitInput | Out-Null
Copy-Item -LiteralPath '.\tests\kits\study_FICTITIOUS_FICTA-001.pdf' -Destination (Join-Path $kitInput 'fixture.pdf')
Copy-Item -LiteralPath '.\tests\kits\sispa_output_FICTITIOUS.json' -Destination (Join-Path $kitInput 'fixture_output.json')
Write-Output $kitInput
.\.venv\Scripts\d2dv.exe serve
```

In **New batch**, select folder input, paste the printed path, and select `tests/kits/sispa_schema.json` as the schema. On **Check file pairs**, inspect the STY0001 row, tick **Include** and approve the pair. Choosing **Run batch** executes the configured Portkey models. Then inspect **Summary**, open the study in **Detailed**, save and undo one review, and download the Excel file.

## Compare with n8n and score a gold set

1. Choose 20–30 studies reviewed by people. Use the same PDFs and D2D outputs for both validators. Include fields the validator accepted, so missed errors can be measured. Preserve the study codes and exact field paths, including record indices or IDs.
2. From the project directory, compare each pair of local study reports. The JSON lists the union of exact paths, both decisions, their recorded reasons and fields missing on either side. A legacy review and an explicit new not-extracted outcome count as different. Inspect and explain every difference against the PDF.

   ```powershell
   .\.venv\Scripts\d2dv.exe compare-n8n .\n8n_report.json .\new_report.json
   ```

3. On the active worksheet of an Excel file, use the headers `study code`, `field path`, `human truth`. Enter one label per field. Allowed labels are `correct`, `incorrect` and `not in pdf`. Judge the D2D extraction against the PDF. Use `incorrect` for a required extraction missing from D2D when the value is in the PDF.
4. Import the sheet and score its completed batch. Replace BATCH_ID with the ID of the batch used to label the sheet. Codes such as STY0001 are assigned independently in each batch.

   ```powershell
   .\.venv\Scripts\d2dv.exe gold import .\gold.xlsx
   .\.venv\Scripts\d2dv.exe gold score BATCH_ID
   ```

   The next successful score binds the pending import to the batch ID. Importing a new workbook replaces the pending import. You can rescore a bound batch after additional review marks. The local database is `batches/gold.sqlite`. To calculate the n8n baseline in the same output, place copies of its reports in a local folder using this batch's `STYxxxx_report.json` names and run `d2dv gold score BATCH_ID --n8n-reports .\baseline`.

5. Inspect overall and per-group counts. A confirmed defect is a positive prediction. A review on a human-labelled error counts as a missed detection. For `not in pdf`, a populated D2D value is an error. Null, blank, empty containers, “not reported”, “not applicable” and “N/A” represent absence. Precision is TP / (TP + FP), recall is TP / (TP + FN), and a zero denominator gives null.

   Missing predictions are listed under `unmatched_fields`, including labels for unprocessed studies. A missing prediction on an `incorrect` label counts as a false negative. On a `correct` label it counts as a true negative. An unmatched `not in pdf` label remains unscored because the report supplies no extraction value. Check coverage and resolve unscored rows before comparing scores. The review-mark false-error rate uses the current human adjudications in this batch.

Keep n8n in use until the differences are explained and the new validator matches or exceeds n8n precision and recall on the same human-labelled fields. The [load test](docs/load_test.md) measures the engine under simulated traffic. Human labels establish scientific performance.

## Maintenance

- **Stages.** `d2dv/ingest/` copies, pairs and approves inputs. The scheduler in `d2dv/engine/` runs PDF reading, rules, AI checking, evidence reconciliation and study reports, then builds batch outputs. Each stage publishes an artifact and records a checkpoint. The FastAPI app and CLI use the same engine.
- **Rules.** The Node bridge in `d2dv/rules/` runs the audited JavaScript. Add deterministic Python checks in `d2dv/rules/checks.py`, give the finding an explicit class and add a fictitious positive and negative case. Bump the rules stage version when changing its behavior. Run the parity suite against `tests/golden/` before changing audited logic.
- **Prompts.** Edit the versioned files in `prompts/` and update the header when the contract changes. OCR and validation use the prompt version in their caches. Batch narrative keys include the prompt and model. Keep response parsing and evidence tests in sync with any output changes.
- **Models.** Set `models.ocr`, `models.validator` and optionally a different `models.second_opinion` in `config/settings.yaml`. Use the corporate gateway slugs. Run `d2dv doctor` for validator connectivity, then check the fictitious kit for structured output and OCR compatibility.
- **Regression and load.** Run `.\.venv\Scripts\pytest.exe -q` for the offline suite and `.\.venv\Scripts\python.exe .\scripts\load_test.py` for the separate 100-study benchmark. The benchmark uses real wall-clock delays of 1–20 seconds per simulated request. The [hosting handoff](HOSTING.md) records the infrastructure decisions for a later deployment.
