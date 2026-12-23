# Phase 6: use cases and demo
- `tests/test_workflows.py` walks each use case through the API; `contracts/e2e` walks them in a browser.
- `seed.py` creates two fictional organizations. History points are invented so trend charts are not empty.
- The CPCSC checklist (`routers/readiness.py`) is an ordinary framework with a baseline, so assessments, evidence and reports work unchanged. Its five steps are computed on each request, so they cannot go stale.
