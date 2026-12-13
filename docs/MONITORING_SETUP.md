# Preparing a database for monitoring

The **Add server** screen has a **Test connection and permissions** button. It runs every check below and shows the SQL to fix
anything that is missing. This page explains the checks.

The app only reads: statistics views, catalog tables, and `EXPLAIN` without `ANALYZE`, which plans a query without running it.
Use a dedicated account, never root or a superuser.

## MySQL 8.0 / 8.4 / 9.x, MariaDB, Aurora MySQL

Performance Schema must be on (it is by default in MySQL 8): `performance_schema=ON` in `my.cnf`. Changing it needs a restart.

```sql
CREATE USER 'dpa_monitor'@'%' IDENTIFIED BY 'choose-a-strong-password';
GRANT SELECT ON performance_schema.* TO 'dpa_monitor'@'%';
GRANT PROCESS, REPLICATION CLIENT ON *.* TO 'dpa_monitor'@'%';
-- Lets the advisor run EXPLAIN on sample queries and read table statistics:
GRANT SELECT ON your_app_db.* TO 'dpa_monitor'@'%';
```

What each part is for:

| Source | Used for |
|---|---|
| `events_statements_summary_by_digest` | Workload per query pattern: time, rows examined, "no index used" counts |
| `QUERY_SAMPLE_TEXT` (8.0.14+) | A real example statement for `EXPLAIN` checks |
| `table_io_waits_summary_by_index_usage` | Unused indexes, full-scan reads |
| `events_errors_summary_global_by_error` | Lock wait timeouts and deadlocks |
| `data_lock_waits`, `INNODB_TRX` | Live lock waits and blockers |
| `SHOW GLOBAL STATUS` / `VARIABLES` | Health metrics and configuration |

Long statements are cut at `performance_schema_max_digest_length` (default 1024 bytes). The advisor skips those, so raise the
setting to 4096 if many of your queries are long.

## PostgreSQL 12–18, Aurora / RDS / Cloud SQL / Azure

1. Load `pg_stat_statements`. It must be in `shared_preload_libraries` (needs a restart). Managed services expose this as a
   parameter-group setting.
2. In the database you will monitor:

```sql
CREATE EXTENSION IF NOT EXISTS pg_stat_statements;
CREATE EXTENSION IF NOT EXISTS hypopg;   -- optional but recommended, see below
CREATE ROLE dpa_monitor LOGIN PASSWORD 'choose-a-strong-password';
GRANT pg_monitor TO dpa_monitor;
GRANT pg_read_all_data TO dpa_monitor;   -- PostgreSQL 14+: needed so EXPLAIN can plan your queries
```

`pg_read_all_data` gives read access to table contents. The app only uses it to plan queries and never reads table rows, but if
your policy forbids it, grant `SELECT` on the application schemas instead, or skip it: suggestions are still made, just without
planner checks.

**hypopg** creates *hypothetical* indexes that exist only in the monitoring session's memory. With it, every suggested index is
tested against the real planner: "cost 15,230 → 42, the planner would use it". This is the closest thing to SQL Server's what-if
analysis. hypopg is available on most Linux packages (`postgresql-17-hypopg`) and on several managed services.

PostgreSQL 16+ plans normalized `$1` queries directly (`EXPLAIN (GENERIC_PLAN)`). Older versions use a forced generic plan
through `PREPARE`.

## SQL Server 2016+, Azure SQL Managed Instance, Amazon RDS for SQL Server

```sql
-- Run as an administrator (sysadmin) on the SQL Server instance
CREATE LOGIN dpa_monitor WITH PASSWORD = 'choose-a-strong-password';
GRANT VIEW SERVER STATE TO dpa_monitor;  -- SQL Server 2022+: VIEW SERVER PERFORMANCE STATE
GRANT VIEW ANY DEFINITION TO dpa_monitor;
USE your_app_db;
CREATE USER dpa_monitor FOR LOGIN dpa_monitor;
GRANT VIEW DATABASE STATE TO dpa_monitor;
GRANT SHOWPLAN TO dpa_monitor;  -- optional: estimated plans for plan-change tracking
```

Enter the application database as the server's database. The workload comes from `sys.dm_exec_query_stats` (literal values
are replaced before anything is stored as query text), health from `sys.dm_os_performance_counters`, and index suggestions combine
the app's own analysis with SQL Server's missing-index DMVs. Plans use `SET SHOWPLAN_XML ON`, which estimates without running
the statement. Statements with `@parameters` are skipped for plan checks. Deadlocks are read from the built-in `system_health`
Extended Events session. The connection uses encryption unless SSL mode is set to *disable*.

## Networking from Docker

- Inside the container, `localhost` is the container itself.
- For a database on the Docker host, use `host.docker.internal`.
- For a database in another container, put both on the same Docker network and use the service name.
- Don't expose database ports to the internet just for monitoring.

## Importing logs

On a server's **Settings** tab you can import:

- MySQL slow query logs.
- PostgreSQL `csvlog` or `jsonlog` files written with `log_min_duration_statement` set.

Statements are grouped by pattern and added to the advisor's workload. Imported logs contain real values, so they stay inside
the app and are never sent to AI.
