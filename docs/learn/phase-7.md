# Phase 7: billing, security, operations
- Stripe Checkout accepts test keys only. There is no webhook yet, so a payment does not change the plan.
- Read `docs/security-review.md` for what was fixed and what is still open.
- `scripts/backup.py` dumps the database and zips uploads.
