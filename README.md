# Falcon Assure

> **Work in progress.** Falcon Assure is still being built. It is not ready for real customer data.

Falcon Assure helps an organization track its security controls, risks, evidence and action plans.
AI can draft text, and a person always decides.

## What is in it

- **Falcon Assure**, the application
- **Falcon Assure Academy**, step-by-step guides
- Frameworks: NIST SP 800-53, SP 800-171, CSF 2.0 and a CPCSC Level 1 checklist. ITSG-33, ITSP.10.033 and ITSP.10.171 can be added.

## Run it

On Windows, with Python 3.12+ and Node 24:

    powershell -ExecutionPolicy Bypass -File start.ps1

Or with Docker (not tested yet):

    cp .env.example .env      # set the two database passwords; DEMO_MODE=true for demo data
    docker compose up --build

| Open | Address |
|---|---|
| Application | http://localhost:5173 |
| Academy | `npm --prefix tutorial ci; npm --prefix tutorial run dev`, then http://localhost:4321 |
| API docs | http://localhost:8000/api/docs |

**Demo sign-in** (demo mode only): `admin@northwind.example`, password `Demo-Falcon-2026!`

## Add the Canadian catalogues

    cd backend
    .venv/Scripts/python -m app.canada

The text comes from the Canadian Centre for Cyber Security. You may copy it for non-commercial use only,
unless you have written permission ([terms](https://www.canada.ca/en/transparency/terms.html)).

## Run the tests

    backend/.venv/Scripts/python -m pytest backend
    npm --prefix frontend test
    npm --prefix contracts/e2e test          # the application must be running

## Still to do

- Try it with a real AI model (only the built-in mock has been used).
- Test Docker, billing with Stripe, and restoring a backup.
- Add mappings between frameworks and CPCSC Level 3.
- Get an independent security review.

More detail is in the [docs](docs/) folder.
