# Phase 0: foundations
- `docker-compose.yml` starts the database, a one-off `setup` job (migrations and catalog), API, worker and web server, in that order.
- `backend/scripts/dev.py` does the same without Docker using a portable PostgreSQL.
- `/api/health` does a real database query, so "healthy" means usable.
