# Hosting handoff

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

The Dockerfile describes a Python 3.13 and Node.js 22 package for IT review, including LibreOffice Writer. Its default command displays CLI help. The build context is restricted to application sources and resources by `.dockerignore`.

| Area | Decisions and work for a hosted service |
| --- | --- |
| Server | Select an approved region and host with encrypted persistent storage for inputs, artifacts, exports and backups. Size CPU, RAM, disk and Portkey quotas with representative pilot measurements. Define retention and test restoring one entire batch. |
| Database | The pilot uses per-batch SQLite and an OS-released runner lock. For multiple workers or replicas, design shared job ownership, transactional claims, review concurrency and schema migrations in Postgres. Keep the PDF and report hashes with the records. |
| SharePoint | Register a Microsoft Graph application with read access scoped to the approved sites. The pilot adapter reads one configured drive. Provision its credential and site-scoped access through the hosted secret store before deployment. |
| SSO | Integrate corporate SSO before providing shared access. Derive reviewer identity and specialist role from server-verified claims. Authorize batch operations, downloads and reviews. Restrict upload sizes and folder inputs to approved storage. |
| Service key | Provision a corporate Portkey service identity with model access, quota and rotation ownership. Inject the secret at runtime from the approved secret store. Limit outbound study traffic to the configured gateway. |
| Operations | Use TLS, enforce same-origin writes and explicitly configure approved hosts. Track status, timings, tokens, priced and unpriced calls. Exclude prompts, PDF text, report values, reviewer notes and credentials from logs. |

The January pilot can collect timings, measured usage and adjudicated errors locally while IT evaluates these decisions.
