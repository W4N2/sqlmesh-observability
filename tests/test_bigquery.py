"""The live scenario (``live_scenario.py``) on a real BigQuery project.

Skipped unless ``BIGQUERY_PROJECT`` is set (``REQUIRE_BIGQUERY_TESTS=1`` makes a skip a failure).
It logs in with Application Default Credentials (``gcloud auth application-default login``), so
no key is needed:

    BIGQUERY_PROJECT    required; use a project of its own
    BIGQUERY_LOCATION   optional, such as US, EU, or australia-southeast1

The scenario creates a few datasets with a random suffix, loads a few hundred rows, and drops
them at the end. Each query is capped at 1 GB billed (``maximum_bytes_billed``); one run bills a
small fraction of BigQuery's monthly free query allowance.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from live_scenario import Engine, require, run
from test_report import collector  # noqa: F401  (a fixture)

require("bigquery", ("BIGQUERY_PROJECT",), "google.cloud.bigquery", "sqlmesh[bigquery]")

pytestmark = pytest.mark.bigquery

BIGQUERY = Engine(
    dialect="bigquery",
    connection="""BigQueryConnectionConfig(
        project=os.environ["BIGQUERY_PROJECT"],
        location=os.environ.get("BIGQUERY_LOCATION"),
        maximum_bytes_billed=10**9,
    )""",
    rows=lambda day, n: f"SELECT DATE '{day}', g, 'ok' FROM UNNEST(GENERATE_ARRAY(1, {n})) AS g",
    upper=False,
    columns="ds DATE, id INT64, status STRING",
)


@pytest.mark.usefixtures("collector")
def test_bigquery_end_to_end(tmp_path: Path) -> None:
    run(tmp_path, BIGQUERY)
