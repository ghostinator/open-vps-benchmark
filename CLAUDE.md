# Claude Code project handoff
Read README.md, docs/ROADMAP.md, docs/SECURITY.md, and AGENTS.md first. This repository is a starter, not production-ready.
## Mission
Open, reproducible VPS benchmarking; local-first; consented private/public submissions; Postal email via https://app.ghosties.email; public methodology and scoring. Support YABS plus native tests.
## Operating rules
- Inspect actual code and tests before modifying. Preserve existing features; don't create parallel subsystems.
- Never deploy, connect to live servers, obtain secrets, or send email without Brandon's explicit approval.
- Never use curl|bash or run unpinned dependencies. Never expose PostgreSQL directly.
- Preserve local-only operation; separate upload, publication and email consent.
- Add migration(s), tests, documentation and rollback for each schema change. Never edit applied migrations.
- Record major decisions and alternatives in docs/DECISIONS.md. Continue autonomously on safe tasks.
- Never claim tests ran unless executed; clearly distinguish working, stubbed, untested and blocked components.
## Immediate priorities
1. Fix authorization and deletion retention issues in api/app.py; implement DB role separation and RLS or audited security-definer access.
2. Add transactional consent enforcement, robust validation, abuse prevention, request limits and secure proxy settings.
3. Implement encrypted email queue, recipient verification, rate limits, Postal worker/webhooks, idempotency and safe retry reconciliation.
4. Build standard benchmark modules with independent, reproducible test profiles; validate tool versions and permissions.
5. Add integration tests with real PostgreSQL, API tests, security tests, Docker build/Compose smoke tests and migrations.
6. Build web UI and public methodology, then deploy only after approval.
