# Document intake for a global validation team

## Scope and evidence

This comparison covers how enterprise document-processing and human-validation products receive work. The D2D task adds a constraint of its own: every study needs the correct PDF, extraction and batch schema. A successful import therefore ends at a reviewable manifest.

The local n8n reference contains a form trigger named “Upload Study and D2D Output”, a validation request webhook and a separate status webhook. This provides a concrete precedent for offering both interactive and automated submission in this project. [Stage 1 workflow](../reference/n8n_workflows/2_D2D_Validator_Stage1_Rule_Based_Checks.json) · [Job status workflow](../reference/n8n_workflows/3_D2D_Validator_Job_Status.json)

The vendor entries below are a preliminary desk comparison. Outbound access to vendor documentation was unavailable in the development environment on 15 December 2026. The links identify first-party references for verification during design review. Product capabilities, licensing and tenant-specific permissions need confirmation before connector selection.

| Product and interface | Intake or validation pattern | Implication for D2D |
| --- | --- | --- |
| Microsoft Azure AI Document Intelligence | The analysis API can receive a document as encoded content or via a source URL. | A URL that points directly to file bytes and a SharePoint link that opens a browser preview require different handling. [Analyze Document API](https://learn.microsoft.com/en-us/rest/api/aiservices/document-models/analyze-document?view=rest-aiservices-v4.0%20%282024-11-30%29) |
| Amazon Textract | The document object supports bytes or an S3 object. Asynchronous document analysis starts from an S3 document location and returns a job ID. | Large scheduled imports can refer to a managed storage object and track execution independently of the browser. [Document](https://docs.aws.amazon.com/textract/latest/APIReference/API_Document.html) · [StartDocumentAnalysis](https://docs.aws.amazon.com/textract/latest/APIReference/API_StartDocumentAnalysis.html) |
| Google Cloud Document AI | Online processing supports individual documents. Batch processing uses Cloud Storage input documents or a prefix and produces output in Cloud Storage. | Offer distinct selection for one item, an explicit list and a whole directory. Show the expanded list before approval. [Send a processing request](https://cloud.google.com/document-ai/docs/send-request) · [BatchDocumentsInputConfig](https://cloud.google.com/document-ai/docs/reference/rest/v1/BatchDocumentsInputConfig) |
| UiPath Document Understanding | Validation Station presents the document alongside extraction results for human validation. | Whichever source supplied the files, retain an immutable copy so the reviewer can inspect the same evidence later. [Present Validation Station](https://docs.uipath.com/activities/other/latest/document-understanding/present-validation-station) |

These products are reference points for interaction design. The D2D validator continues to use the corporate Portkey gateway for AI processing.

## Source choices

| Source | What the user supplies | Where it fits | Status |
| --- | --- | --- | --- |
| Upload files | One or more reports and D2D outputs | A small batch assembled on a workstation | Pilot |
| ZIP archive | One or more archives, including nested directories of PDFs and outputs | A packaged handoff from another team | Pilot, dedicated intake mode |
| Local or synced folders | One path per line, recursively enumerated | A local collection or synced SharePoint/OneDrive library | Pilot |
| Network share | A Windows UNC path readable by the account running the validator | Departmental file servers | Uses folder intake. Verify access and throughput on a representative corporate share. |
| SharePoint / OneDrive link | An item or folder sharing link or a selected library location | API clients with a configured Microsoft 365 library | Optional API connector. The pilot web form uses ZIP delivery. |
| Managed object storage | A bucket or container plus object keys, a prefix, or a versioned index file | Repeatable, large machine-generated batches | Candidate when an upstream producer already uses that store |
| Approved HTTPS document link | A direct file URL or a list of URLs from a known internal service | Systems that expose downloadable files | Candidate per provider. A browser preview or login URL requires a connector. |
| Other enterprise repositories | A Box, Google Drive, Veeva Vault or other repository item ID/link | Teams whose source of record is outside Microsoft 365 | Candidate per actual repository, identity model and owner |
| Pipeline or API submission | A manifest of explicit PDF–JSON pairs, uploaded schema and file tokens | Doc2Data can identify the correct pairing when it creates the extraction | Local receiving API available with explicit upload pairs and a schema upload |
| SFTP, watched folders or email attachments | A delivery directory, event or message with attachments | Legacy producers and unattended delivery | Assess only if the pilot identifies a recurring producer and an owner |

## Recommended sequence

1. **Pilot file uploads, ZIP archives, local folders and network shares.** Track time to an approved manifest, unresolved pairs and reasons for failed imports. ZIP is a delivery format. Count its individual files and report duplicates, unsupported members and unmatched pairs. For very large deliveries, evaluate archive expansion limits and resumable transfer before offering a hosted upload service.
2. **Verify the optional SharePoint connector against the pilot tenant.** Start with one approved library, a single file link and a folder link. Use Microsoft Graph to resolve sharing links to drive items and enumerate folder children, including pagination. Decide with IT whether access acts on behalf of the reviewer or through a site-scoped application identity. Preserve item identity, available version information and the hash of the downloaded copy. [Resolve a sharing link](https://learn.microsoft.com/en-us/graph/api/shares-get?view=graph-rest-1.0) · [List children](https://learn.microsoft.com/en-us/graph/api/driveitem-list-children?view=graph-rest-1.0) · [Selected permissions](https://learn.microsoft.com/en-us/graph/permissions-selected-overview)
3. **Choose the next connector from actual team demand.** Record the repository behind links users call “X” and “Y”, whether the links identify files or folders, typical batch size and how D2D outputs arrive. If Doc2Data already knows both file IDs, prioritize paired API submission. If several teams deliver cloud-storage prefixes, prioritize that storage provider.

All proposed connectors feed the same ingest, deduplication, pairing and approval workflow. List access-denied, expired-link and missing-file outcomes in the manifest. If a source changes after approval, use the approved local copy for that run. Keep access tokens and signed download URLs out of manifests, logs and reports. Hosted identity, SSO and other remote providers remain design work for the pilot.

## Connect a Microsoft 365 library

The local web server reads one SharePoint Online document library or OneDrive for Business drive in the Microsoft public cloud. An administrator supplies an Entra application in the corporate tenant and grants it read access to the pilot site (for example, Graph application permission `Sites.Selected` with a site-specific read grant). The drive ID identifies the document library in Graph. Use a fictitious test folder for the first live run.

Set these values in the local server environment or the project's git-ignored `.env` file. Store the client credential in the approved secret store for managed deployments.

| Setting | Value |
| --- | --- |
| `D2DV_SHAREPOINT_TENANT_ID` | Entra directory (tenant) ID |
| `D2DV_SHAREPOINT_CLIENT_ID` | Application (client) ID |
| `D2DV_SHAREPOINT_CLIENT_SECRET` | Current client secret value, supplied locally |
| `D2DV_SHAREPOINT_DRIVE_ID` | Graph drive ID of the approved library |

1. Start `d2dv serve` and open `http://127.0.0.1:8000/api/sources/sharepoint`. A successful token request and drive-root lookup produce `{"available":true}`.
2. Copy `tests/kits/study_FICTITIOUS_FICTA-001.pdf` and `tests/kits/sispa_output_FICTITIOUS.json` into the test library as `fixture.pdf` and `fixture_output.json`. Upload `tests/kits/sispa_schema.json` to `PUT /api/uploads?name=sispa_schema.json`.
3. Send the returned upload token as `schema_upload` and the folder link in the `sharepoint_links` array to `POST /api/batches`. Open the resulting batch in **Batch history** and verify the two filenames, hashes and pair before approval.

Links from a library's address bar resolve through the configured drive. Microsoft **Copy link** sharing URLs can also resolve through Graph when the app has access to the shares endpoint. Some tenants or site-scoped grants restrict opaque sharing links. In that case open the folder in the library and use its address-bar path. The connector keeps drive/item identity in the manifest. Authentication tokens, sharing URLs and signed download links are excluded.

## Import from a Power Automate desktop flow

An attended desktop flow can use the team's SharePoint connection and invoke the local validator on the same workstation. The Entra application settings above apply to the validator's direct Graph connector. This Power Automate route uses the connection selected inside the desktop flow. Its SharePoint actions must be available to the user in the chosen Power Platform environment.

1. For the first run, place copies of `tests/kits/study_FICTITIOUS_FICTA-001.pdf` and `tests/kits/sispa_output_FICTITIOUS.json` in a SharePoint test folder as `fixture.pdf` and `fixture_output.json`. In Power Automate for desktop, create a flow and add the SharePoint action **Get file content using path**. Select the corporate connection and site, then choose `fixture.pdf` in the file picker. Run the action. A successful action with nonempty content verifies read access. Use `tests/kits/sispa_schema.json` as the extraction schema for this batch.
2. For a batch, select the source library and folder in **Get files (properties only)**. For each file, use **Get file content** with its SharePoint identifier. Include nested items when required and check the returned count against the source folder. Store the downloaded bytes in a fresh temporary delivery folder on this workstation, preserving relative paths. Use **Convert binary data to file** for a binary result, or **Convert Base64 to file** for the connector's base64 content field. The flow creates the local copies. Keep the extraction schema as a separate local file. Stop on a retrieval or conversion error before submitting the folder.
3. With the default pilot workspace, add **Run application** after the loop. Set the application to the project's `.venv\Scripts\d2dv.exe`, the working folder to the project directory, and the arguments to `batch create --source "%BatchFolder%" --schema "%SchemaFile%"`. Supply the temporary folder and schema paths in those two flow variables. Wait for completion and check the exit code.
4. On exit code zero, open **Batch history** in the local validator and check the manifest. The batch awaits human approval. The manifest records the local delivery paths and content hashes for this route. A tenant-side acceptance test should verify one known PDF and matching JSON arriving together from SharePoint before extending the flow to larger folders.

[SharePoint connector actions](https://learn.microsoft.com/en-us/connectors/sharepointonline/) · [Use cloud connectors in desktop flows](https://learn.microsoft.com/en-us/power-automate/desktop-flows/cloud-connectors)

## Submitting from Doc2Data

The local API accepts a producer-supplied manifest independently of the web form. Run the sender on the validator workstation while the local server is running. Upload the schema, each study and each extraction as raw bytes with `PUT /api/uploads?name=<encoded-filename>`. Each response contains an `upload` token. Tokens belong to the current server process.

POST the tokens to `/api/batches` with `Content-Type: application/json`. For example:

```json
{
  "schema_upload": "<schema token>",
  "pairs": [
    {"study": "<first study token>", "output": "<first output token>"},
    {"study": "<second study token>", "output": "<second output token>"}
  ]
}
```

A successful submission returns HTTP 201 with a `batch_id` and consumes the tokens. The validator preserves the declared pairs even when filenames differ. Invalid or duplicate declared documents return HTTP 400 without publishing a partial batch. Inspect the result at `GET /api/batches/{batch_id}/manifest`. A reviewer opens Batch history and approves the pairs before starting validation.

The Study sources menu offers file upload, ZIP archives, local or synced folders and Windows network shares. Network shares use the Windows account running the validator. For SharePoint, download the batch folder and drop its ZIP into the web form. Automatic Doc2Data submission uses the local API.

A producer on the workstation can also invoke the included sender after extraction:

```powershell
.\.venv\Scripts\python.exe .\scripts\submit_d2d_batch.py .\delivery.json
```

The delivery file uses paths relative to its directory or absolute paths. For example:

```json
{"schema_file":"schema.json","pairs":[{"study":"study.pdf","output":"extraction.json"}]}
```

The sender prints the batch ID after the local validator accepts the delivery. The producer owns the trigger that invokes the sender.
