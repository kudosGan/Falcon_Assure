# Phase 2: frameworks and assessments
- `catalog.py` reads NIST OSCAL JSON. Parameters like `{{ insert: param, ... }}` become "[Assignment: ...]".
- One assessment row per system and control. `services/compliance.py` holds what happens after a change.
- The dashboard is live counts; the trend comes from one snapshot row per day.
