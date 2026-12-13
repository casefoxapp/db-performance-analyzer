# Copyright 2026 CaseFox (https://casefox.com)
# SPDX-License-Identifier: Apache-2.0
"""Recognise statements that are this app's own monitoring work, so they never count as the
customer's workload. Everything the collectors, the advisor and the preflight checks run falls
into one of these groups:

* statements that can't be indexed: EXPLAIN, SHOW, SET, DESCRIBE, USE, PREPARE / DEALLOCATE;
* server-variable and session lookups: SELECT @@x, VERSION(), CONNECTION_ID(), current_setting();
* reads of the system catalogs: performance_schema, information_schema, sys, mysql and pg_*;
* hypopg (what-if index) calls.

Application queries almost never do any of these; ORM housekeeping that does (SELECT @@...,
information_schema lookups during migrations) can't be helped by an index either."""
import re

_LEADING_COMMENTS = re.compile(r"^\s*(?:/\*.*?\*/\s*|--[^\n]*\n\s*)*", re.S)
_PREFIX = re.compile(
    r"(?:EXPLAIN|SHOW|SET|DESCRIBE|DESC|USE|PREPARE|DEALLOCATE|DISCARD|RESET|BEGIN|COMMIT|ROLLBACK|START\s+TRANSACTION)\b"
    r"|SELECT\s+(?:@@|VERSION\s*\(|CONNECTION_ID\s*\(|CURRENT_SETTING\s*\(|PG_BACKEND_PID\s*\(|PG_IS_IN_RECOVERY\s*\("
    r"|CURRENT_USER\b|CURRENT_DATABASE\s*\(|DATABASE\s*\(|\?\s*$|\$1\s*$|1\s*$)",
    re.I)
_CATALOG = re.compile(
    r"(?<![\w$])[`\[]?(?:performance_schema|information_schema|sys|mysql|msdb)[`\]]?\s*\.\s*[`\[]?\w"
    r"|(?<![\w$])pg_(?:catalog|stat_\w+|statio_\w+|class|namespace|index|indexes|attribute|attrdef|settings|roles|authid"
    r"|database|extension|available_extensions|locks|tables|views|proc|constraint|type|inherits|db_role_setting|replication_slots"
    r"|postmaster_start_time|current_wal_lsn|last_wal_\w+|last_xact_replay_timestamp|wal_lsn_diff|size_pretty"
    r"|total_relation_size|relation_size|hba_file_rules|user|shadow|is_in_recovery"
    r"|table_size|indexes_size|database_size|has_role|blocking_pids|get_indexdef|get_constraintdef|relation_filenode"
    r"|ls_\w+|read_file|stat_file|sleep)\b"
    r"|(?<![\w$])(?:has_schema_privilege|has_table_privilege|SERVERPROPERTY|HAS_PERMS_BY_NAME|DATABASEPROPERTYEX)\s*\("
    r"|(?<![\w$])hypopg\w*\s*\(",
    re.I)


def is_own_query(text):
    """True when `text` (normalized or literal SQL) is monitoring work rather than application load."""
    if not text or not isinstance(text, str):
        return False
    body = _LEADING_COMMENTS.sub("", text, count=1)
    if _PREFIX.match(body):
        return True
    return bool(_CATALOG.search(body))
