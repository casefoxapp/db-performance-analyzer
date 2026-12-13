# Roadmap

## Done in 0.2

- Scheduled collection per server, counter deltas, restart/reset detection, retention.
- Health metrics with history; anomaly detection against each server's own baseline; query regressions; webhook alerts.
- Schema inventory (tables, columns, cardinality, indexes, index usage, foreign keys).
- Index Advisor: SQL parsing with sqlglot, candidate generation, existing-index coverage, merging, workload-share scoring,
  hypopg / EXPLAIN validation, online DDL with rollback, unused/redundant index review, schema insights.
- AI layer (OpenAI-compatible): index review with schema-checked additions, health diagnosis, query explanation, chat.
- Preflight permission checklist, users, password reset, one-step install, Portainer stack.

## Next

1. Seasonality-aware baselines (same hour of day / day of week) to cut false alarms on batch-heavy servers.
2. Before/after tracking: detect when a suggested index appears and measure the affected queries' latency change.
3. Workload capture from `events_statements_history_long` for MySQL < 8.0.14 (no QUERY_SAMPLE_TEXT).
4. Partial and expression index suggestions (e.g. `WHERE deleted_at IS NULL`, `lower(email)`).
5. MySQL invisible-index trial workflow, guided from the UI.
6. Email alerts and per-server alert rules.
7. Roles (read-only viewers) and SSO (OIDC).
8. Prebuilt multi-arch image published to a registry.

The app never executes CREATE INDEX or DROP INDEX and never claims guaranteed gains.
