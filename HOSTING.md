# Hosting the validator

## Cloud pilot on Render

The pilot uses a single Render Free web service for short validation runs. Its filesystem is temporary. When Render spins down, restarts or replaces the instance, the running job and its inputs, checkpoints and reports can be lost. Download results during the test session. Long unattended batches and durable history belong on a host with persistent storage and an available worker. [Render Free service limits](https://render.com/docs/free)

1. Push the project, including `render.yaml` and `Dockerfile`, to your private GitHub repository. On GitHub, verify the branch shows both files. The Git repository contains the application. Batch uploads and credentials stay out of it.
2. In a free Render workspace select **New → Blueprint**, connect the private repository and select the branch containing `render.yaml`. The preview should list one **Free** web service at **$0**. If it lists **Starter**, a disk or a charge, leave the preview and reopen it from the updated branch. Stay within the workspace's free usage quotas. [Render dashboard](https://dashboard.render.com/)
3. Enter a Portkey key authorized for this host in the **PORTKEY_API_KEY** secret and apply the free Blueprint. Render generates **D2DV_PILOT_PASSWORD** and supplies the external HTTPS origin and listening port. Validation and OCR use the corporate gateway and its usual model billing. The service must be able to reach the gateway.
4. When the service shows **Live**, copy its HTTPS URL. Open it in a private browser window and sign in as **tester** using the generated password in the service's **Environment** tab. Use this account for one tester. Corporate SSO and individual reviewer identities belong to the shared-service rollout.
5. For the first test, copy `tests/kits/study_FICTITIOUS_FICTA-001.pdf` to `fixture.pdf` and `tests/kits/sispa_output_FICTITIOUS.json` to `fixture_output.json`. The matching names let the validator pair them. Under **New batch → Upload files**, select the two copies and attach `tests/kits/sispa_schema.json` under **Extraction schema**. Create the manifest, inspect the pair, include medium-confidence pairs if needed, then approve it and select **Run batch**.
6. Open **Detailed** and download the Excel workbook and any per-study JSON reports you need. A fresh instance starts with an empty batch history. You can upload a new kit from another device even with the workstation off.

Use fictitious studies for this deployment test. Use an approved host and gateway credentials before uploading corporate studies.

## Temporary private test with VS Code

Run the validator on your workstation and use VS Code's private port forwarding to reach it from another device. This is a personal test session. The workstation, VS Code and the validator must stay running. The first test uses the fictitious kit in `tests/kits/`. The remote pilot uses a separate batch directory, `batches/remote-pilot/`.

1. Open the project folder in VS Code. Open the **Ports** view (Command Palette: **Ports: Focus on Ports View**), choose **Forward a Port** and enter `8010`. Sign in to the port forwarding service if prompted.
2. Verify the port visibility is **Private** (owner access). Copy the HTTPS **Forwarded Address** for that port. The forwarding service authenticates the tester. [VS Code port forwarding](https://code.visualstudio.com/docs/debugtest/port-forwarding)
3. In PowerShell in the project folder, start the pilot. Paste the forwarded address when prompted:

```powershell
$pilotUrl = Read-Host 'Private HTTPS forwarded address for port 8010'
.\.venv\Scripts\d2dv.exe serve --port 8010 --preview-origin $pilotUrl
```

4. Open the forwarded address on the other device and sign in with the same account. Upload the fictitious study ZIP and its schema. Verify the pair in the manifest. Model checks use the local gateway configuration when you approve and run the batch.
5. To finish, stop the forwarded port in VS Code and press Ctrl+C in PowerShell. The next test session can reopen the batches from the same pilot directory. If VS Code assigns a new address, start the server with that exact origin.

The test server listens on the local loopback interface. The app accepts browser requests from the specified HTTPS origin. File and ZIP uploads are available in this mode. The API rejects server file paths, network shares and SharePoint link imports for remote sessions.

## Hosting handoff for a shared service

The Docker image packages Python 3.13, Node.js 22 and LibreOffice Writer. Its default command starts `d2dv serve-hosted` on `0.0.0.0:$PORT` (default 10000). By default it requires a disk mounted at `/var/data` for durable batches. The free pilot explicitly sets `D2DV_EPHEMERAL_STORAGE=true` to use the container filesystem. The startup script prepares `/var/data/batches` and runs the validator as an unprivileged user. Only the health probe `GET /healthz` is anonymous. For a custom domain set `D2DV_PUBLIC_ORIGIN` to its exact HTTPS origin.

| Area | Decisions and work for a hosted service |
| --- | --- |
| Server | Select an approved region and host with encrypted persistent storage for inputs, artifacts, exports and backups. Size CPU, RAM, disk and Portkey quotas with representative pilot measurements. Define retention and test restoring one entire batch. |
| Database | The pilot uses per-batch SQLite and an OS-released runner lock. For multiple workers or replicas, design shared job ownership, transactional claims, review concurrency and schema migrations in Postgres. Keep the PDF and report hashes with the records. |
| SharePoint | Register a Microsoft Graph application with read access scoped to the approved sites. The pilot adapter reads one configured drive. Provision its credential and site-scoped access through the hosted secret store before deployment. |
| SSO | Integrate corporate SSO before providing shared access. Derive reviewer identity and specialist role from server-verified claims. Authorize batch operations, downloads and reviews. Restrict upload sizes and folder inputs to approved storage. |
| Service key | Provision a corporate Portkey service identity with model access, quota and rotation ownership. Inject the secret at runtime from the approved secret store. Limit outbound study traffic to the configured gateway. |
| Operations | Use TLS, enforce same-origin writes and explicitly configure approved hosts. Track status, timings, tokens, priced and unpriced calls. Exclude prompts, PDF text, report values, reviewer notes and credentials from logs. |

The January pilot can collect timings, measured usage and adjudicated errors locally while IT evaluates these decisions.
