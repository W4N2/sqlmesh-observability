"""The live scenario (``live_scenario.py``) on MotherDuck.

Skipped unless ``MOTHERDUCK_TOKEN`` and ``MOTHERDUCK_DATABASE`` are set
(``REQUIRE_MOTHERDUCK_TESTS=1`` makes a skip a failure). Use a scratch database; the test creates
and drops its own schemas in it:

    MOTHERDUCK_TOKEN=$(cat ~/.motherduck/token) MOTHERDUCK_DATABASE=sqlmesh_obs_test \\
        pytest tests/test_motherduck.py -v

MotherDuck runs DuckDB, but SQLMesh connects through an ``md:`` URL that attaches the one
database, so schema creation and transactions go over the remote connection.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from live_scenario import Engine, require, run
from test_report import collector  # noqa: F401  (a fixture)

require("motherduck", ("MOTHERDUCK_TOKEN", "MOTHERDUCK_DATABASE"), "duckdb", "sqlmesh")

pytestmark = pytest.mark.motherduck

MOTHERDUCK = Engine(
    dialect="duckdb",
    connection="""MotherDuckConnectionConfig(
        database=os.environ["MOTHERDUCK_DATABASE"],
        token=os.environ["MOTHERDUCK_TOKEN"],
    )""",
    rows=lambda day, n: f"SELECT DATE '{day}', i, 'ok' FROM range(1, {n} + 1) AS t(i)",
    upper=False,
)


@pytest.mark.usefixtures("collector")
def test_motherduck_end_to_end(tmp_path: Path) -> None:
    run(tmp_path, MOTHERDUCK)
