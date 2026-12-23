# Deployment

1. Linux host with Docker. Copy `.env.example` to `.env`; long random database passwords.
2. Set `DEMO_MODE=false`, `COOKIE_SECURE=true`, `APP_ORIGIN=https://your.domain`. Use `DEPLOYMENT_MODE=single` for one customer.
3. `docker compose up -d --build`. Put a TLS reverse proxy in front of port 5173. Keep 8000 and 5432 private.
4. Open the app and create the first organization.
5. Email: point `SMTP_HOST` at a real server in `docker-compose.yml` (authentication and TLS are not yet supported in `mail.py`; add them first).
6. Backups: `python scripts/backup.py` nightly; copy `backups/` off the machine; test a restore monthly.
7. Tutorial: `npm --prefix tutorial run build`, serve `tutorial/dist` on its own subdomain.

A production platform admin has no sign-up screen; insert the user with the database owner account.
