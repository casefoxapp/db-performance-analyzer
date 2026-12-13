# Copyright 2026 CaseFox (https://casefox.com)
# SPDX-License-Identifier: Apache-2.0
import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("APP_DATA_DIR", tempfile.mkdtemp(prefix="dpa-test-"))
os.environ.setdefault("APP_SCHEDULER", "off")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402
from app.advisors.catalog import Catalog  # noqa: E402


def table(schema, name, rows, columns, indexes=()):
    return {"schema": schema, "name": name, "rows": rows, "engine": "InnoDB", "stats": {},
            "columns": [{"name": c, "type": t, "base_type": t.split("(")[0], "nullable": True, "ndv": ndv} for c, t, ndv in columns],
            "indexes": [{"name": n, "columns": cols, "include": [], "unique": u, "primary": n == "PRIMARY", "partial": False,
                         "expression": False, "method": "btree", "scans": None} for n, cols, u in indexes]}


@pytest.fixture
def shop():
    """A small shop schema: orders (1M rows), customers (100k), order_items (5M)."""
    data = {"tables": [
        table("shop", "orders", 1_000_000, [("id", "int", 1_000_000), ("customer_id", "int", 100_000), ("status", "varchar", 4),
                                             ("created_at", "datetime", 900_000), ("total", "decimal", 50_000), ("notes", "text", None)],
              [("PRIMARY", ["id"], True)]),
        table("shop", "customers", 100_000, [("id", "int", 100_000), ("email", "varchar", 100_000), ("country", "varchar", 50),
                                             ("name", "varchar", 90_000)],
              [("PRIMARY", ["id"], True), ("ix_country", ["country"], False)]),
        table("shop", "order_items", 5_000_000, [("id", "int", 5_000_000), ("order_id", "int", 1_000_000), ("sku", "varchar", 20_000),
                                                 ("qty", "int", 50)],
              [("PRIMARY", ["id"], True)]),
        table("shop", "tiny", 50, [("id", "int", 50), ("code", "varchar", 50)], [("PRIMARY", ["id"], True)]),
    ]}
    return Catalog(data, "mysql")
