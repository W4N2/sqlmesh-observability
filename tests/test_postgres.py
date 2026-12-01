"""The live scenario (``live_scenario.py``) on a real Postgres server.

Skipped unless ``POSTGRES_HOST`` is set (``REQUIRE_POSTGRES_TESTS=1`` makes a skip a failure).
CI starts a Postgres container for it. Locally:

    docker run -d --name sqlmesh-obs-pg -p 55432:5432 \\
        -e POSTGRES_USER=obs -e POSTGRES_PASSWORD=obs -e POSTGRES_DB=obs postgres:16-alpine
    POSTGRES_HOST=localhost POSTGRES_PORT=55432 POSTGRES_USER=obs POSTGRES_PASSWORD=obs \\
        POSTGRES_DATABASE=obs pytest tests/test_postgres.py -v

POSTGRES_PORT defaults to 5432, and POSTGRES_USER, POSTGRES_PASSWORD, and POSTGRES_DATABASE to
``postgres``.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from live_scenario import Engine, require, run
from test_report import collector  # noqa: F401  (a fixture)

require("postgres", ("POSTGRES_HOST",), "psycopg2", "sqlmesh[postgres]")

pytestmark = pytest.mark.postgres

POSTGRES = Engine(
    dialect="postgres",
    connection="""PostgresConnectionConfig(
        host=os.environ["POSTGRES_HOST"],
        port=int(os.environ.get("POSTGRES_PORT", "5432")),
        user=os.environ.get("POSTGRES_USER", "postgres"),
        password=os.environ.get("POSTGRES_PASSWORD", "postgres"),
        database=os.environ.get("POSTGRES_DATABASE", "postgres"),
    )""",
    rows=lambda day, n: f"SELECT DATE '{day}', g, 'ok' FROM generate_series(1, {n}) AS g",
    upper=False,
)


@pytest.mark.usefixtures("collector")
def test_postgres_end_to_end(tmp_path: Path) -> None:
    run(tmp_path, POSTGRES)
