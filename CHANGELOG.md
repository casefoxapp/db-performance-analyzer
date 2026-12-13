# Changelog

## 0.5.0 (December 2026)

### Changed
- **Index Advisor: every column is checked against the queries.** A key column must be filtered, joined, compared,
  sorted or grouped by a query the index is meant to help; a covering column must be read by one; nothing filtered by
  equality may follow a range column. Suggestions that fail are trimmed or dropped.
- **Covering columns are all or nothing.** When suggestions for several queries merge, or MySQL's key-width limit is
  reached, columns that can't cover a whole query are left out instead of making the index wider for nothing.
- **Stricter AI index review.** The AI now gets, for every query, the columns it filters, joins, compares, sorts, groups
  and reads (names only, never values), plus full details of each existing index: size, reads, writes, flags and partial
  or expression definitions. It must cite the query and role for every column it proposes, and runs at temperature 0
  where the model allows. Every AI suggestion is checked like the rules' own; rejected ones are listed with the reason.

### Upgrading
- No database changes. Back up the `dpa_data` volume as usual before swapping the image.

## 0.4.0 (December 2026)

### Added
- **SQL Server** support (2016+, Azure SQL Managed Instance, Amazon RDS for SQL Server): workload from
  `sys.dm_exec_query_stats`, health counters, schema, missing-index DMVs, estimated plans, deadlocks, Always On status.
- **Alerts** by e-mail, Slack, Microsoft Teams, webhook and **SMS** (your own Twilio or Plivo account), each with its own minimum
  severity and event types. Your own limits on any metric. Alert history.
- **Weekly report** by e-mail, comparing each server's week with the week before.
- **Release markers** (by hand or `POST /api/markers` with an API token), automatic before/after comparison, markers on the
  Health charts, and **query regressions** linked to releases, including execution-plan changes.
- **Blocking and deadlock history** with the statements involved and the worst blockers.
- **Workload by application** from SQL comment tags, rules or schema.
- **Replication monitoring** with alerts when replication stops.
- **Settings drift**: hourly copies of every setting, change alerts, and comparing two servers.
- **Amazon CloudWatch** metrics for RDS and Aurora, and a disk-full forecast with alerts.
- **Read-only viewer** accounts.
- **Security checks** with suggested fixes.
- **Partitioning and archiving advice** for large tables.
- Index impact, query rewrite suggestions, configuration advisor, storage forecast, schema change log and workload
  comparison.
- The app's own monitoring statements are left out of all statistics.

### Changed
- The app's database is upgraded on first start; back up the data volume if you might go back to 0.3.

## 0.2.0
- Scheduled collection, health metrics and anomaly detection, Index Advisor with hypopg / EXPLAIN validation, AI assistant,
  users, Portainer stack.
