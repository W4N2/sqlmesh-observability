"""One short prod history on a real warehouse, shared by the live engine tests.

``test_snowflake.py``, ``test_postgres.py``, and ``test_bigquery.py`` describe their engine with
an :class:`Engine` and call :func:`run`. Everything else in the suite runs on DuckDB; these tests
catch what DuckDB hides, such as how an engine cases unquoted names.

The history:
- days 1-14 at 10 rows a day, then day 15 at 500 rows: the ``volume_anomaly`` audit fails
  (non-blocking) and the row-count monitor flags an anomaly;
- a forward-only change adds a column (the schema monitor records it);
- a new model fails its blocking ``not_null`` audit, so prod is not promoted.

The test works in schemas with a random suffix and drops them at the end. SQLMesh state stays in
a local DuckDB file.
"""

from __future__ import annotations

import dataclasses
import json
import os
import typing as t
import uuid
from pathlib import Path

import pytest


def require(engine: str, needed: t.Sequence[str], module: str, extra: str) -> None:
    """Skip the calling module unless the engine's settings and driver are present.

    ``REQUIRE_<ENGINE>_TESTS=1`` turns a skip into a failure, for runs that must not skip.
    """
    required = os.environ.get(f"REQUIRE_{engine.upper()}_TESTS") == "1"

    def unavailable(reason: str) -> None:
        if required:
            pytest.fail(f"{engine} tests are required here, but {reason}")
        pytest.skip(reason, allow_module_level=True)

    missing = [name for name in needed if not os.environ.get(name)]
    if missing:
        unavailable(f"set {', '.join(missing)} to run the {engine} test")
    try:
        __import__(module)
    except ImportError:
        unavailable(f"the {engine} driver is missing: pip install '{extra}'")


@dataclasses.dataclass(frozen=True)
class Engine:
    dialect: str
    # The ``connection=...`` expression for the generated config.py; reads os.environ there.
    connection: str
    # A SELECT of ``rows`` rows (ds, id, status) for one day, as the engine writes it.
    rows: t.Callable[[str, int], str]
    # Unquoted names become upper case (Snowflake) rather than lower case (Postgres, DuckDB).
    upper: bool
    # Column types of the source table, in the engine's SQL.
    columns: str = "ds DATE, id INT, status VARCHAR(16)"


CONFIG_PY = """
import os
from sqlmesh.core.config import *  # noqa: F403  (each engine's connection config)
from sqlmesh_observability import install

config = install(
    Config(
        gateways={
            "live": GatewayConfig(
                connection=__CONNECTION__,
                state_connection=DuckDBConnectionConfig(database=__STATE__),
            )
        },
        default_gateway="live",
        model_defaults=ModelDefaultsConfig(dialect=__DIALECT__, start="2024-01-01"),
    ),
    "live",
    schema=__OBS_SCHEMA__,
    monitors={"volume": True, "schema": True},
    sample_rows=2,
)
"""

EVENTS = """
MODEL (
  name __OBS__.events,
  owner 'data-eng',
  kind INCREMENTAL_BY_TIME_RANGE (time_column ds, batch_size 1),
  cron '@daily',
  audits (
    not_null(columns := (id)),
    volume_anomaly(time_column := ds, source := __OBS__.events),
    relationships(column := id, to := __RAW__.src, field := id),
    row_count_matches(to := __RAW__.src, to_condition := ds BETWEEN @start_ds AND @end_ds),
    dimension_anomaly(dimension := status, time_column := ds, source := __OBS__.events)
  )
);

SELECT ds, id, status__EXTRA__ FROM __RAW__.src WHERE ds BETWEEN @start_ds AND @end_ds
"""

BROKEN = """
MODEL (
  name __OBS__.broken,
  owner 'payments',
  kind INCREMENTAL_BY_TIME_RANGE (time_column ds, batch_size 1),
  cron '@daily',
  audits (not_null(columns := (id)))
);

SELECT ds, CAST(NULL AS INT) AS id FROM __OBS__.events WHERE ds BETWEEN @start_ds AND @end_ds
"""


def _plan(context: t.Any, **kwargs: t.Any) -> None:
    context.plan("prod", auto_apply=True, no_prompts=True, **kwargs)


def _leaf(name: str) -> str:
    return name.split(".")[-1].strip('"').lower()


def run(tmp_path: Path, engine: Engine) -> None:
    from sqlmesh.core.context import Context
    from sqlmesh.utils.errors import PlanError
    from test_report_data import decode

    from sqlmesh_observability.alerts import run_monitor
    from sqlmesh_observability.audits import copy_audits
    from sqlmesh_observability.reader import load_report_data
    from sqlmesh_observability.report import render_report

    suffix = uuid.uuid4().hex[:8]
    obs, raw, log = f"obs_{suffix}", f"raw_{suffix}", f"observability_{suffix}"
    root = tmp_path / "project"
    (root / "models").mkdir(parents=True)
    config = (
        CONFIG_PY.replace("__CONNECTION__", engine.connection)
        .replace("__STATE__", repr(str(tmp_path / "state.duckdb")))
        .replace("__DIALECT__", repr(engine.dialect))
        .replace("__OBS_SCHEMA__", repr(log))
    )
    (root / "config.py").write_text(config)
    copy_audits(root)

    def write(name: str, body: str, extra: str = "") -> None:
        text = body.replace("__OBS__", obs).replace("__RAW__", raw).replace("__EXTRA__", extra)
        (root / "models" / f"{name}.sql").write_text(text)

    def add_days(first: int, last: int, rows: int) -> None:
        for day in range(first, last + 1):
            adapter.execute(f"INSERT INTO {raw}.src {engine.rows(f'2024-01-{day:02d}', rows)}")

    write("events", EVENTS)
    context = Context(paths=str(root))
    adapter = context.engine_adapter
    try:
        adapter.execute(f"CREATE SCHEMA {raw}")
        adapter.execute(f"CREATE TABLE {raw}.src ({engine.columns})")
        add_days(1, 14, rows=10)

        _plan(context, execution_time="2024-01-15")
        add_days(15, 15, rows=500)
        context.run(execution_time="2024-01-16")

        write("events", EVENTS, extra=", 1 AS added_col")
        context.load()
        _plan(context, forward_only=True, execution_time="2024-01-16")
        write("broken", BROKEN)
        context.load()
        with pytest.raises(PlanError):
            _plan(context, execution_time="2024-01-16")

        data = load_report_data(root)
        by_leaf = {_leaf(m.model_name): m for m in data.models}
        events, broken = by_leaf["events"], by_leaf["broken"]

        assert events.owner == "data-eng" and broken.owner == "payments"
        assert {name.lower() for name, _ in events.columns} >= {"ds", "id", "status"}
        assert {a.audit_name for a in events.audits if a.status == "pass"} >= {
            "not_null",
            "relationships",
            "row_count_matches",
        }
        volume = [a for a in events.audits if a.audit_name == "volume_anomaly"]
        assert [(a.interval_start or "")[:10] for a in volume if a.status == "fail"] == [
            "2024-01-15"
        ]
        assert all(a.blocking is False for a in volume)
        dimension = [a for a in events.audits if a.audit_name == "dimension_anomaly"]
        assert [(a.interval_start or "")[:10] for a in dimension if a.status == "fail"] == [
            "2024-01-15"
        ]

        (series,) = [s for s in events.metrics if s.metric_name == "row_count"]
        assert series.points[-1].value == 500 and series.points[-1].anomaly
        assert [(c.column_name.lower(), c.change_type) for c in events.schema_changes] == [
            ("added_col", "added")
        ]

        # One batch per day, several at once, so more than one may fail before the plan stops.
        failures = broken.failing_blocking_audits
        assert failures and {f.audit_name for f in failures} == {"not_null"}
        for failure in failures:
            assert failure.violation_count and len(failure.samples) == 2
            for row in map(json.loads, failure.samples):
                assert row.get("ID", row.get("id")) is None

        edges = {(_leaf(p), _leaf(n.model_name)) for n in data.lineage for p in n.parents}
        assert ("events", "broken") in edges

        payload = decode(render_report(data))
        assert payload["summary"]["models"]["fail"] == 1
        assert {i["kind"] for i in payload["issues"]} >= {"blocking", "anomaly", "warning"}

        assert run_monitor(path=root) == 0
    finally:
        from sqlglot import exp

        # SQLMesh quotes its physical schema: "sqlmesh__" plus the schema in the engine's case.
        # drop_schema quotes the way each engine does (BigQuery uses backticks).
        physical = f"sqlmesh__{obs.upper() if engine.upper else obs}"
        for schema, quoted in ((obs, False), (physical, True), (raw, False), (log, False)):
            try:
                adapter.drop_schema(
                    exp.Table(db=exp.to_identifier(schema, quoted=quoted)), cascade=True
                )
            except Exception:
                pass
        context.close()
