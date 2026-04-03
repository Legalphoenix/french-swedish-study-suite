# French and Swedish Study Suite

A shared serious-study web suite for French and Swedish.

The two language products share one runtime, one design system, and one backend:

- `french/` contains the French landing page and module routes.
- `swedish/` contains the Swedish landing page and module routes.
- `suite/` contains the shared frontend shell, styles, and curriculum JSON.
- `backend/study_suite_service.py` serves the static app plus the persistence API.

## Local run

```bash
python3 backend/study_suite_service.py serve \
  --host 127.0.0.1 \
  --port 8790 \
  --db-path ./output/progress.db \
  --static-root . \
  --content-root ./suite/data
```

Then open:

- `http://127.0.0.1:8790/french/`
- `http://127.0.0.1:8790/swedish/`

## Notes

- Progress is server-side, backed by SQLite.
- The API lives under `/api`.
- Legacy split routes remain available as chooser pages:
  - `/french/question-negation/`
  - `/swedish/word-order-switchboard/`
