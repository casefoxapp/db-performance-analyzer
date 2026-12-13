## What this changes

<!-- One fix or feature per pull request. Link the issue: Fixes #123 -->

## How it was tested

- [ ] `pytest -q` passes in `backend/`
- [ ] `npm run build` passes in `frontend/`
- [ ] Tried against: <!-- MySQL x.y / PostgreSQL x / SQL Server 20xx -->

## Checklist

- [ ] Monitored servers are still only read (no DDL, no setting changes, no `EXPLAIN ANALYZE`)
- [ ] New statements run on monitored servers are recognised by `own_queries.py`
- [ ] Nothing but normalized query text can reach an AI provider
- [ ] Docs and `CHANGELOG.md` updated if behaviour changed
- [ ] No existing feature, setting or button removed
