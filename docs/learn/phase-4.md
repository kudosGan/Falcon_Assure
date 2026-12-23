# Phase 4: AI
- One interface, three providers (`services/ai.py`). JSON schemas force a fixed answer shape.
- Organization text is wrapped in a randomly named tag and the system prompt says it is data.
- Nothing is written until a person accepts a draft (`routers/ai.py`, `apply`), and no path there sets a status.
