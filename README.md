# Falcon Assure

Multi-tenant governance, risk and compliance (GRC) platform with AI-assisted drafting.

## Run it

With Docker:

    cp .env.example .env      # set the two database passwords; DEMO_MODE=true for demo data
    docker compose up --build

Without Docker on Windows (Python 3.12+, Node 24; PostgreSQL comes from a Python package):

    powershell -ExecutionPolicy Bypass -File start.ps1

| Service | Address |
|---|---|
| Application | http://localhost:5173 (`/`, `/product`, `/app`) |
| API and docs | http://localhost:8000/api/docs |
| Falcon Assure Academy | `npm --prefix tutorial ci; npm --prefix tutorial run dev`, then http://localhost:4321 |
| Mail catcher (Docker only) | http://localhost:8025 |

Demo sign-in (demo mode only): `admin@northwind.example`, `manager@`, `owner@`, `auditor@`,
password `Demo-Falcon-2026!`. Platform admin: `platform@falcon.example`.

Reset demo data: `cd backend; .venv/Scripts/python -m app.seed --reset`

## Canadian catalogues

    cd backend; .venv/Scripts/python -m app.canada

Downloads ITSG-33, ITSP.10.033 and ITSP.10.171 from cyber.gc.ca. **The text may be reproduced for non-commercial purposes
only, unless you have written permission** ([terms](https://www.canada.ca/en/transparency/terms.html)). It is not stored in
this repository. Run it again after `app.seed` on a new database.

## Tests

    backend/.venv/Scripts/python -m pytest backend      # API, isolation, security, workflows
    npm --prefix frontend test                          # translations complete
    npm --prefix contracts/e2e test                     # browser flows (app must be running)
    (cd contracts/e2e; npx playwright test guides)      # walks the user guides; needs a fresh demo
    API_BASE_URL=http://localhost:8000 pytest contracts/api_tests

## Layout

    backend/    FastAPI, SQLAlchemy Core, Alembic (SQL migration with row-level security)
    frontend/   React, TypeScript, Vite, Tailwind, TanStack Query, Recharts
    contracts/  what a second backend must satisfy
    tutorial/   Falcon Assure Academy, the user guides (Astro Starlight)
    docs/       architecture, decisions, deployment, security review, learning notes

## Known limits

- NIST SP 800-53, SP 800-171 Rev. 3 and CSF 2.0 are imported automatically; each framework can be downloaded as CSV. ITSG-33, ITSP.10.033 and ITSP.10.171 are downloaded on request (below).
- No mappings between frameworks ship with the product, and there is no Level 3 list. The CPCSC Level 2 baseline is all 98
  requirements of ITSP.10.171, matched by the published count. Confirm it against the official Level 2 documents.
- The interface is in English and French; API error messages and PDF/CSV reports are English only.
- Search uses a local word-hashing embedding: it matches words, not meaning.
- Claude and Ollama calls are implemented but have only been exercised through the mock provider.
- Billing works only with Stripe test keys and has not been run against Stripe.
