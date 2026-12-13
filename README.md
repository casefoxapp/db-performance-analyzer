<div align="center">

# CaseFox DB Performance Analyzer

**Find the indexes your database is missing, and prove they worked.**

Self-hosted performance monitoring for **MySQL**, **PostgreSQL** and **SQL Server**. It recommends indexes from your real workload,
measures the speed-up afterwards, links slow-downs to the release that caused them, and alerts you by e-mail, Slack, Teams or SMS.
One Docker container, a read-only monitoring account, free and open source.

### [⬇ Download the ready-built version](https://www.casefox.com/database-performance-analyzer/index.html)

Docker image · Portainer package · step-by-step installation guide

[![License: Apache 2.0](https://img.shields.io/badge/license-Apache%202.0-blue.svg)](LICENSE)
![Version](https://img.shields.io/badge/version-0.4.0-blue.svg)
![MySQL](https://img.shields.io/badge/MySQL-8.0%20%7C%208.4%20%7C%209.x-4479A1.svg)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-12--18-336791.svg)
![SQL Server](https://img.shields.io/badge/SQL%20Server-2016%2B-CC2927.svg)

</div>

![Index Advisor](docs/images/advisor.png)

## Why

Most slow databases are missing an index or two, run a query that can't use one, or changed after a release. Finding out which
usually means hours with `EXPLAIN`, slow logs and dashboards that show *that* something is slow but not *why*. This app watches
the real workload continuously and turns it into concrete, reviewable SQL, then checks whether each change actually helped.

**It never changes your servers.** The monitoring account is read-only, and every index, setting or security fix is shown as SQL
for you to review and apply.

## Features

### Find what to fix

- **Index Advisor**, similar to SQL Server's missing-index suggestions. It reads the workload from `performance_schema`,
  `pg_stat_statements` or `sys.dm_exec_query_stats` (and from imported slow logs) and parses every query pattern. For each table
  it works out the equality, range, join, sort and output columns, then proposes indexes in the right column order, with
  covering columns where they fit.
  - Skips anything an existing index already serves, and merges overlapping suggestions into one index.
  - Ranks suggestions by the share of query time they affect.
  - Checks each suggestion against the database's own planner: on PostgreSQL with `hypopg` it estimates the plan cost before
    and after a *hypothetical* index; on MySQL and SQL Server it shows the current plan evidence, such as a full scan.
  - Gives ready-to-run online DDL (`CREATE INDEX CONCURRENTLY`, `ALGORITHM=INPLACE, LOCK=NONE`, `ONLINE = ON`) with a
    rollback statement.
- **Query rewrite suggestions** for what an index alone can't fix: functions on columns, wildcard searches, deep OFFSET paging,
  ORDER BY RAND(), NOT IN subqueries, SELECT * on wide tables, huge result sets and probable N+1 loops.
- **Configuration advisor**: compares server settings with what the server actually did, such as buffer pool or shared_buffers
  against data size, temp tables spilling to disk, work_mem, checkpoints, connections, autovacuum, MAXDOP and memory. Each
  finding comes with the exact `SET PERSIST` / `ALTER SYSTEM` / `sp_configure` statement.
- **Index cleanup**: unused and redundant indexes, with a safe way to test before dropping them (`INVISIBLE` on MySQL).
- **Partitioning and archiving advice** for large tables with a date column, with the DDL for each engine.
- **Security checks**: unencrypted connections, weak password storage, accounts without passwords, remote administrator logins,
  broad privileges, pg_hba.conf rules, xp_cmdshell and similar, each with the fix.

### Prove it worked

- **Index impact**: when a new index appears, from the advisor or created by anyone, the affected queries are compared before
  and after ("orders lookup: 45 ms → 9.5 ms, -79%").
- **Releases and regressions**: mark deployments by hand or from your CI pipeline with an API token (`POST /api/markers`). Each
  release gets an automatic before/after comparison and a line on the charts, and any query that got slower or switched to a
  different execution plan afterwards is linked to it.
- **Workload comparison**: any two periods side by side, showing which queries got slower or faster, which are new or gone, and
  how server metrics moved.

![Release before/after comparison](docs/images/releases.png)

### Know when something goes wrong

- **Health dashboard**: throughput, query time, connections, sessions, cache hit ratio, lock waits, deadlocks, long transactions,
  temp tables, replication lag and more, every minute, with history.
- **Anomaly detection** against each server's own 7-day baseline (median and median absolute deviation), fixed safety limits,
  and **your own limits on any metric**.
- **Alerts** by e-mail, Slack, Microsoft Teams, webhook and **text message** (your own Twilio or Plivo account). Each channel
  chooses its minimum severity and which events it receives.
- **Weekly report** by e-mail: every server's week compared with the week before.
- **Blocking and deadlock history** with both statements and the worst blockers.
- **Replication monitoring**: replica threads and errors, connected replicas, PostgreSQL slots holding WAL, SQL Server
  availability groups, with alerts when replication stops.
- **Settings drift**: every setting copied hourly; changes are listed and alerted, and two servers can be compared side by side.
- **Amazon RDS and Aurora**: CPU, memory, free storage, IOPS and latency from CloudWatch, and a disk-full forecast.

![Health dashboard](docs/images/health.png)

![Alert channels, including SMS](docs/images/alerts.png)

### Understand the workload

- **Query explorer**: top queries for any time window, each query's history and its execution plan.
- **Workload by application**: database time per application, service or endpoint, from SQL comment tags
  (`/* app:billing */`, sqlcommenter), your own rules, or the schema.
- **Storage and schema changes**: size history, growth forecast, bloat and fragmentation, and a log of every table, column and
  index change.
- **Live activity**: running sessions and who is blocking whom.
- **AI assistant** (optional, bring your own OpenAI-compatible key): reviews index suggestions, diagnoses health against history,
  explains slow queries and answers questions. Only normalized query text, with every literal replaced by `?` or `$1`, is ever
  sent.

![Top queries](docs/images/queries.png)

### Safe by design

- Only read-only statements on monitored servers: statistics views, catalog queries and `EXPLAIN` without `ANALYZE`.
- The app's own monitoring queries are left out of every statistic.
- Passwords, API keys and tokens stored encrypted; non-root container.
- Administrator and read-only viewer accounts; API tokens can only post release markers.

## Get started

### Option 1: ready-built (recommended)

Download the Docker image or the Portainer package from the
**[download page](https://www.casefox.com/database-performance-analyzer/index.html)**, which also has a step-by-step
installation and upgrade guide.

### Option 2: build from source

You need Docker (Docker Desktop on Windows or macOS, or Docker Engine with the Compose plugin on Linux).

```sh
git clone <this repository>
cd <repository folder>
docker compose up -d --build
```

Or run `sh install.sh` (Linux / macOS) or `powershell -ExecutionPolicy Bypass -File install.ps1` (Windows).

Then open **http://localhost:9191**. The first visitor creates the administrator account. No configuration file is needed; to use
another port, set `DPA_PORT` in `.env`. Portainer users: see [docs/PORTAINER.md](docs/PORTAINER.md).

To try it without your own databases: `docker compose --profile test-databases up -d` starts MySQL 8.4 on port 3307 and
PostgreSQL 17 on port 5433.

### Add a database

Under **Add server**, enter the connection details and select **Test connection and permissions**. A checklist shows what works
and gives the exact SQL to fix anything that doesn't, including the statements to create a least-privilege monitoring user.
Details per engine: [docs/MONITORING_SETUP.md](docs/MONITORING_SETUP.md).

| Engine | Versions | Needs |
|---|---|---|
| MySQL, MariaDB, Aurora MySQL | 8.0, 8.4, 9.x | Performance Schema (on by default) |
| PostgreSQL, RDS, Aurora, Cloud SQL, Azure | 12 to 18 | `pg_stat_statements`; `hypopg` optional |
| SQL Server, Azure SQL MI, RDS for SQL Server | 2016 and later | `VIEW SERVER STATE` |

## Settings

- **AI**: provider address, model and API key (stored encrypted), whether query text may be sent, and whether the daily analysis
  includes an AI review.
- **Monitoring**: how long history is kept and the daily automatic analysis.
- **Alerts & reports**: alert channels (including SMS), event types, your own metric limits, the mail server and the weekly report.
- **Integrations**: API tokens for posting release markers from deploy pipelines, with ready-to-copy examples.
- **Users**: administrators or read-only viewers.
- **My account**: change your password.
- **Forgotten password**: run `docker compose exec dpa python -m app.reset_password <username>`. In Portainer, run
  `python -m app.reset_password <username>` from the container console.

## Data and backups

Everything lives in the `dpa_data` Docker volume: the SQLite database and the generated encryption key (`secret.key`). Back up
the volume. If you set `APP_SECRET_KEY` yourself, back that up too: without it, saved database passwords and keys can't be
decrypted.

## Development

```powershell
cd backend; py -3.12 -m venv .venv; .venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
pytest
uvicorn app.main:app --reload --port 8000
```

```powershell
cd frontend; npm install; npm run dev    # Vite proxies /api to port 8000
```

How the advisor works: `backend/app/advisors/`.
- `sql_analysis.py`: column usage per table.
- `candidates.py`: index candidates, coverage check, merging and scoring.
- `validation.py`: hypopg / EXPLAIN checks.
- `index_health.py`: unused and redundant indexes.
- `index_advisor.py`: ties the steps together and adds the optional AI review.

Contributions are welcome: see [CONTRIBUTING.md](CONTRIBUTING.md). Security problems: [SECURITY.md](SECURITY.md).
What changed in each version: [CHANGELOG.md](CHANGELOG.md).

## License

Developed by [CaseFox](https://casefox.com). Licensed under the Apache License 2.0; see [LICENSE](LICENSE).
Redistributions, modified or not, must keep the attribution notices in [NOTICE](NOTICE) (Apache 2.0, Section 4(d)).

