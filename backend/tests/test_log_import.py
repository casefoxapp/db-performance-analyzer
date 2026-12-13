# Copyright 2026 CaseFox (https://casefox.com)
# SPDX-License-Identifier: Apache-2.0
from app.collectors.log_import import parse_mysql_slow_log, parse_postgres_csv, parse_postgres_json


def test_mysql_slow_log_basic():
    sample = ("# Time: 2026-01-01T00:00:00Z\n# User@Host: app[app] @ localhost []\n"
              "# Query_time: 1.25  Lock_time: 0.0 Rows_sent: 2  Rows_examined: 100\n"
              "use shop;\nSET timestamp=1735689600;\nSELECT * FROM orders WHERE id=1;\n")
    rows = parse_mysql_slow_log(sample)
    assert len(rows) == 1
    assert rows[0]["rows_examined"] == 100
    assert rows[0]["rows_sent"] == 2
    assert rows[0]["query_time_seconds"] == 1.25
    assert rows[0]["query_text"] == "SELECT * FROM orders WHERE id=1;"


def test_postgres_csvlog_without_header():
    line = ('2026-01-01 00:00:00.000 UTC,"app","shop",123,"10.0.0.1:5000",abc.1,1,"SELECT",2026-01-01 00:00:00 UTC,3/4,0,LOG,00000,'
            '"duration: 152.300 ms  statement: SELECT * FROM orders WHERE customer_id = 7",,,,,,,,,"psql","client backend",,0\n')
    rows = parse_postgres_csv(line)
    assert rows == [{"query_text": "SELECT * FROM orders WHERE customer_id = 7", "duration_ms": 152.3}]


def test_postgres_jsonlog():
    text = '{"timestamp":"2026-01-01","message":"duration: 3.5 ms  execute <unnamed>: SELECT 1 FROM t WHERE a = $1"}\n{"message":"connection received"}\n'
    rows = parse_postgres_json(text)
    assert rows == [{"query_text": "SELECT 1 FROM t WHERE a = $1", "duration_ms": 3.5}]
