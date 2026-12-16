# Hosting the validator

## Cloud pilot on Render

Render runs the web page and the batch engine on one server. An attached disk holds the batch files, SQLite databases, model caches and reports across restarts. The tester can close the browser or turn off the workstation after submitting a batch. A Vercel Functions deployment would also need an external job runner and persistent storage for this application.

1. Push the project, including `render.yaml` and `Dockerfile`, to your private GitHub repository. On GitHub, verify the branch shows both files. The Git repository contains the application. Batch uploads and credentials stay out of it.
2. Sign in to Render and select **New → Blueprint**. Connect the private repository, select the branch that contains `render.yaml` and review the quoted price. The Blueprint provisions one **Starter** web service and a **5 GB** persistent disk for the single-study pilot. Both are billed. [Render dashboard](https://dashboard.render.com/) · [Persistent disks](https://render.com/docs/disks)
3. Enter a Portkey key authorized for this host in the **PORTKEY_API_KEY** secret and apply the Blueprint. Render generates **D2DV_PILOT_PASSWORD** and supplies the external HTTPS origin and listening port. The service must be able to reach the corporate Portkey gateway to run model checks.
4. When the service shows **Live**, copy its HTTPS URL. Open it in a private browser window and sign in as **tester** using the generated password in the service's **Environment** tab. Use this account for one tester. Corporate SSO and individual reviewer identities belong to the shared-service rollout.
5. For the first test, copy `tests/kits/study_FICTITIOUS_FICTA-001.pdf` to `fixture.pdf` and `tests/kits/sispa_output_FICTITIOUS.json` to `fixture_output.json`. The matching names let the validator pair them. Under **New batch → Upload files**, select the two copies and attach `tests/kits/sispa_schema.json` under **Extraction schema**. Create the manifest, inspect the pair, include medium-confidence pairs if needed, then approve it and select **Run batch**.
6. Open **Detailed** and download the Excel file. Open the same URL from a second device with the workstation off. After a service restart, reopen the completed batch and verify the report is available. Continue a paused batch with **Resume**, or an interrupted batch with **Run batch**, to reuse checkpoints.

Use fictitious studies for this deployment test. Use an approved host and gateway credentials before uploading corporate studies. Keep one instance and one worker with the attached disk. Size memory and storage for larger pilot batches separately. When the test ends, remove the service and disk from Render to end their charges after saving any reports you need.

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

The Docker image packages Python 3.13, Node.js 22 and LibreOffice Writer. Its default command starts `d2dv serve-hosted` on `0.0.0.0:$PORT` (default 10000). The startup script prepares the mounted disk under `/var/data` and runs the validator as an unprivileged user. Only the health probe `GET /healthz` is anonymous. For a custom domain set `D2DV_PUBLIC_ORIGIN` to its exact HTTPS origin.

| Area | Decisions and work for a hosted service |
| --- | --- |
| Server | Select an approved region and host with encrypted persistent storage for inputs, artifacts, exports and backups. Size CPU, RAM, disk and Portkey quotas with representative pilot measurements. Define retention and test restoring one entire batch. |
| Database | The pilot uses per-batch SQLite and an OS-released runner lock. For multiple workers or replicas, design shared job ownership, transactional claims, review concurrency and schema migrations in Postgres. Keep the PDF and report hashes with the records. |
| SharePoint | Register a Microsoft Graph application with read access scoped to the approved sites. The pilot adapter reads one configured drive. Provision its credential and site-scoped access through the hosted secret store before deployment. |
| SSO | Integrate corporate SSO before providing shared access. Derive reviewer identity and specialist role from server-verified claims. Authorize batch operations, downloads and reviews. Restrict upload sizes and folder inputs to approved storage. |
| Service key | Provision a corporate Portkey service identity with model access, quota and rotation ownership. Inject the secret at runtime from the approved secret store. Limit outbound study traffic to the configured gateway. |
| Operations | Use TLS, enforce same-origin writes and explicitly configure approved hosts. Track status, timings, tokens, priced and unpriced calls. Exclude prompts, PDF text, report values, reviewer notes and credentials from logs. |

The January pilot can collect timings, measured usage and adjudicated errors locally while IT evaluates these decisions.
