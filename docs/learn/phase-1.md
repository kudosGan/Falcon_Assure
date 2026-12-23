# Phase 1: tenancy and sign-in
- Two layers of isolation. The API checks permissions; PostgreSQL row-level security filters every query by `app.org_id` (`db.py`, `set_tenant`).
- The app logs in as `falcon_app`, which owns nothing, so it cannot switch the policies off.
- Sign-in happens before we know the organization, so two small database functions look up only the ids.
- Read `auth.py` first, then `tests/test_isolation.py`: the tests show the attacks that must fail.
