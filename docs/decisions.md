# Decisions

| Decision | Why |
|---|---|
| The SQL migration is the schema's source of truth; SQLAlchemy reflects it (Core, no ORM classes) | RLS, composite keys and grants are SQL anyway, and the C# backend can use the same file |
| Composite foreign keys `(org_id, id)` | Foreign-key checks ignore row-level security |
| `SECURITY DEFINER` functions for sign-in and platform admin | The app role never needs to bypass RLS |
| A common service is a system flagged `is_common_service` | It is assessed exactly like any system |
| Server-side sessions, not JWT | Can be revoked; cookie is HttpOnly |
| Portable PostgreSQL for development (pixeltable-pgserver) | This machine has no Docker |
| Hashing embeddings in pgvector | No data leaves the machine and no model download; upgradeable in one function |
| AI calls Claude through the official SDK with structured output and server-side fallbacks | Valid JSON, and a declined request can be retried by the service |
| Rate limiter in process memory | One API process today; move to Redis before scaling out |
| Approval needs `assessments:create` | Control Owners edit but cannot approve |
| Risk trends are hidden from attribute-limited users | Snapshots are organization-wide and would reveal hidden systems |
| All phases built continuously | Requested on 2026-12-23, replacing the stop-after-each-phase rule |
| A Control Owner can edit any control on a system they can see, not only their own | Permissions are per feature; limit by system with attributes. Tighten here if owners must be restricted |
| CPCSC Level 1 ships as IDs and titles with a link, without criteria text | canada.ca requires written permission for commercial redistribution. Whether even IDs and titles may be sold is the product owner's call before release |
| Canadian catalogues are downloaded by `python -m app.canada`, never committed or imported automatically | Requested on 2026-12-23. Commercial redistribution needs written permission, so importing is the operator's choice |
| ITSG-33 comes from the Cyber Centre's Annex 4A spreadsheet | It carries the Annex 3A definitions and both profiles in columns, which is safer to read than the 3 MB web page |
| CPCSC Level 2 baseline = all of ITSP.10.171 | Both are 98. The program pages do not say they are the same set; confirm when Level 2 documents are published |
| Level 3 shows both published counts (130+ and 201) | The official sources disagree; choosing one would be a guess |
| No built-in CMMC to CPCSC mapping | No approved mapping was supplied; users import one |
| The product name comes from `PRODUCT_NAME` on the server, read by the web app from `/api/config` | One place to change it. The tutorial site and its text still name the product directly |
