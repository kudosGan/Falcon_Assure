# Architecture

    Browser ── React app (5173) ── /api proxy ── FastAPI (8000) ── PostgreSQL + pgvector
                                                    │    └── uploads/ (storage interface)
                                                    ├── Claude API or Ollama (per organization)
                                 worker ── Redis ───┘

Each request: cookie -> session -> user and organization -> one transaction with `app.org_id` set -> router.
Row-level security reads `app.org_id`, so a query that forgets to filter still returns only your rows.

## Data model

```mermaid
erDiagram
  organizations ||--o{ users : has
  organizations ||--o{ roles : has
  roles ||--o{ users : grants
  frameworks ||--o{ controls : contains
  frameworks ||--o{ baselines : offers
  baselines }o--o{ controls : selects
  controls ||--o{ mappings : maps
  organizations ||--o{ systems : owns
  systems ||--o{ assessments : has
  controls ||--o{ assessments : assessed_by
  systems ||--o{ assessments : "inherited from"
  assessments ||--o{ evidence : proven_by
  assessments ||--o{ comments : has
  assessments ||--o{ assessment_history : records
  policies ||--o{ policy_versions : versions
  policies }o--o{ controls : addresses
  systems ||--o{ risks : carries
  assessments ||--o{ risks : raises
  systems ||--o{ plans : has
  plans ||--o{ tasks : contains
  risks ||--o{ tasks : treated_by
  organizations ||--o{ audit_log : records
  organizations ||--o{ ai_drafts : records
  organizations ||--o{ chunks : "searchable text"
```
