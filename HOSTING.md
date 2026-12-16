# Hosting handoff

The pilot runs on the operator's computer with SQLite and a loopback web server. The Dockerfile describes the Python 3.13 and Node.js 22 application package for IT review, with LibreOffice Writer for local Word conversion. Its default command displays CLI help. The build context is restricted to application sources and resources by `.dockerignore`.

| Area | Decisions and work for a hosted service |
| --- | --- |
| Server | Select an approved region and host with encrypted persistent storage for inputs, artifacts, exports and backups. Size CPU, RAM, disk and Portkey quotas with representative pilot measurements. Define retention and test restoring one entire batch. |
| Database | The pilot uses per-batch SQLite and an OS-released runner lock. For multiple workers or replicas, design shared job ownership, transactional claims, review concurrency and schema migrations in Postgres. Keep the PDF and report hashes with the records. |
| SharePoint | Register a Microsoft Graph application with read access scoped to the approved sites. The pilot adapter reads one configured drive. Provision its credential and site-scoped access through the hosted secret store before deployment. |
| SSO | Integrate corporate SSO before providing shared access. Derive reviewer identity and specialist role from server-verified claims. Authorize batch operations, downloads and reviews. Restrict upload sizes and folder inputs to approved storage. |
| Service key | Provision a corporate Portkey service identity with model access, quota and rotation ownership. Inject the secret at runtime from the approved secret store. Limit outbound study traffic to the configured gateway. |
| Operations | Use TLS, enforce same-origin writes and explicitly configure approved hosts. Track status, timings, tokens, priced and unpriced calls. Exclude prompts, PDF text, report values, reviewer notes and credentials from logs. |

The January pilot can collect timings, measured usage and adjudicated errors locally while IT evaluates these decisions.
