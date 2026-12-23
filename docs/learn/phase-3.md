# Phase 3: risk and action plans
- Score = likelihood x impact (`services/risk.py`). Residual is after treatment.
- Tasks can have a parent and a predecessor; `check_task` walks the chain to reject loops.
- CSV export prefixes cells starting with `=` so a spreadsheet will not run them.
