# Contributing

Thanks for helping improve CaseFox DB Performance Analyzer. Bug reports, fixes, new checks and documentation are all welcome.

## Ground rules

These keep the app safe to point at production databases. Pull requests that break them can't be merged.

- **Monitoring is read-only.** The app only runs statistics views, catalog queries and `EXPLAIN` without `ANALYZE` on
  monitored servers. It never creates, drops or alters anything, and never changes a server setting. Index, configuration and
  security fixes are shown as suggestions for a person to review.
- **No real data leaves the app.** Only normalized query text (literals replaced by `?` or `$1`) may be sent to an AI provider.
  Query samples, imported logs and table contents are never sent anywhere.
- **Secrets are stored encrypted** (`encrypt_secret` / `decrypt_secret`) and are never returned by the API.
- **Every statement the app runs on a monitored server must be recognised as its own** by
  `backend/app/collectors/own_queries.py`, so it stays out of the workload statistics. Add a test when you add a query.

## Development setup

Requirements: Python 3.12, Node.js 22, and optionally Docker for the test databases.

```sh
# backend
cd backend
python -m venv .venv
.venv/bin/pip install -r requirements-dev.txt   # Windows: .venv\Scripts\pip
.venv/bin/python -m uvicorn app.main:app --reload --port 8000

# frontend (in a second terminal; proxies /api to port 8000)
cd frontend
npm ci
npm run dev
```

Open http://localhost:5173. The first visitor creates the administrator account. App data goes to `backend/data`
(set `APP_DATA_DIR` to put it elsewhere).

Sample databases to monitor: `docker compose --profile test-databases up -d` starts MySQL on port 3307 and PostgreSQL on
port 5433.

## Before you open a pull request

```sh
cd backend && .venv/bin/python -m pytest -q
cd frontend && npm run build     # type-checks and builds
```

- Keep changes focused: one fix or feature per pull request.
- Add or update tests for backend logic (parsers, advisors, alert rules).
- Update `README.md`, `docs/` and `CHANGELOG.md` when behaviour changes.
- Engine-specific code lives in `backend/app/collectors/<engine>.py`. A new check should work on MySQL, PostgreSQL and SQL
  Server, or degrade quietly where an engine can't support it.
- Don't remove existing features or settings in a pull request that is about something else.

## Reporting bugs

Open an issue with the app version (Settings → About), the database engine and version, what you did and what happened.
Remove host names, passwords and query values from logs and screenshots.

Security problems: please don't open a public issue; see [SECURITY.md](SECURITY.md).

## License

By contributing you agree that your contribution is licensed under the Apache License 2.0, as described in
[LICENSE](LICENSE), and that the attribution in [NOTICE](NOTICE) stays in place.
