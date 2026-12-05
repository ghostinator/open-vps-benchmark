# Architecture decisions
- Python FastAPI + PostgreSQL + Docker Compose for simple self-hosting; alternative Node stack deferred.
- Bearer management capabilities for anonymous submissions; optional accounts later.
- No direct email sends from benchmark client. Postal integration remains backend-only.
- Conservative public sanitizer; no raw YABS output in public results.
- Local-only benchmark is default; uploads and publication require separate opt-in.
