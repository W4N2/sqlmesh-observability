"""The package's own tables keep one spelling on every engine, quoted or not.

SQLMesh's adapters quote names when they create, insert, or delete, and leave them unquoted when
they fetch. On Snowflake, ``CREATE TABLE "observability"."invocations"`` and
``SELECT ... FROM observability.invocations`` (which resolves to ``OBSERVABILITY.INVOCATIONS``)
are different tables, so every name the package writes must already be in the engine's case.
These tests run each engine's adapter over a mocked connection, record the SQL it would send, and
check that every name resolves to one spelling. No server or driver is needed, except
Snowflake's connector, which the dev extra installs.
"""

from __future__ import annotations

import collections
import datetime
import typing as t
from unittest import mock

import pytest
import sqlglot
from sqlglot import exp
from sqlglot.dialects.dialect import Dialect

NOW = datetime.datetime(2024, 1, 2, tzinfo=datetime.timezone.utc)
ENGINES = ["snowflake", "postgres", "bigquery"]


def _adapter(dialect: str = "snowflake") -> t.Tuple[t.Any, t.List[str]]:
    """``dialect``'s engine adapter over a mocked connection, and the SQL it executes."""
    # The drivers are in the dev extra, so CI runs every engine.
    if dialect == "snowflake":
        pytest.importorskip("snowflake.connector")
        from sqlmesh.core.engine_adapter.snowflake import SnowflakeEngineAdapter as Adapter
    elif dialect == "postgres":
        from sqlmesh.core.engine_adapter.postgres import PostgresEngineAdapter as Adapter
    else:
        pytest.importorskip("google.cloud.bigquery")
        from sqlmesh.core.engine_adapter.bigquery import BigQueryEngineAdapter as Adapter

    executed: t.List[str] = []
    cursor = mock.Mock()
    cursor.fetchone.return_value = None
    cursor.fetchall.return_value = []
    connection = mock.NonCallableMock()
    connection.cursor.return_value = cursor
    adapter = Adapter(lambda *a, **k: connection, dialect=dialect)

    def record(sql: str, *args: t.Any, **kwargs: t.Any) -> None:
        executed.append(sql)
        adapter._query_data = iter([])  # where BigQuery's fetchone and fetchall read results

    # Every engine sends its SQL through _execute, whatever its client (BigQuery has no cursor).
    adapter._execute = record  # type: ignore[method-assign]
    if dialect == "bigquery":
        # Dataset and table lookups go straight to the client API; there is no SQL to check.
        adapter._db_call = lambda *a, **k: None  # type: ignore[method-assign]
        adapter.table_exists = lambda *a, **k: True  # type: ignore[method-assign]
    return adapter, executed


def _spellings(statements: t.Iterable[str], dialect: str) -> t.Dict[str, t.Set[str]]:
    """Each name, by its lower-case form, to the spellings the engine resolves it to.

    A quoted name resolves as written; an unquoted one as the engine normalizes it.
    """
    normalizer = Dialect.get_or_raise(dialect)
    found: t.Dict[str, t.Set[str]] = collections.defaultdict(set)
    for sql in statements:
        for expression in sqlglot.parse(sql, read=dialect):
            for identifier in expression.find_all(exp.Identifier) if expression else ():
                name = identifier.name
                if not identifier.quoted:
                    name = normalizer.normalize_identifier(identifier.copy()).name
                found[identifier.name.lower()].add(name)
    return found


def _inconsistent(statements: t.Sequence[str], dialect: str) -> t.Dict[str, t.Set[str]]:
    return {k: v for k, v in _spellings(statements, dialect).items() if len(v) > 1}


def _invocation() -> t.Any:
    from sqlmesh_observability.collector import AuditRun, Invocation, ModelRun, SchemaCapture

    return Invocation(
        invocation_id="inv-1",
        command="plan",
        environment="prod",
        plan_id="plan-1",
        started_at=NOW,
        finished_at=NOW,
        status="success",
        models=[
            ModelRun(
                invocation_id="inv-1",
                model_name='"DB"."OBS"."EVENTS"',
                snapshot_id="s1",
                version="v1",
                interval_start=0,
                interval_end=86_400_000,
                batch_index=0,
                execution_time=0,
                audit_only=False,
                environment="prod",
                started_at=NOW,
                finished_at=NOW,
                status="success",
            )
        ],
        audits=[
            AuditRun(
                invocation_id="inv-1",
                audit_name="not_null",
                model_name='"DB"."OBS"."EVENTS"',
                snapshot_id="s1",
                version="v1",
                physical_table='"DB"."sqlmesh__OBS"."OBS__EVENTS__1"',
                interval_start=0,
                interval_end=86_400_000,
                environment="prod",
                finished_at=NOW,
            )
        ],
        schemas=[
            SchemaCapture(
                invocation_id="inv-1",
                model_name='"DB"."OBS"."EVENTS"',
                snapshot_id="s1",
                version="v1",
                action="create",
                previous_snapshot_ids=(),
                columns=(("ID", "INT"),),
                recorded_at=NOW,
            )
        ],
    )


@pytest.mark.parametrize("dialect", ENGINES)
def test_writer_names_resolve_to_one_spelling(dialect: str) -> None:
    from sqlmesh_observability.monitors import MonitorSettings
    from sqlmesh_observability.writer import Writer

    adapter, executed = _adapter(dialect)
    writer = Writer(mock.Mock(), "gw", monitors=MonitorSettings(schema=True))
    with mock.patch.object(Writer, "_adapter", return_value=adapter):
        writer.write(_invocation())

    assert any("invocations" in sql.lower() for sql in executed)
    assert _inconsistent(executed, dialect) == {}


@pytest.mark.parametrize("dialect", ENGINES)
def test_watermark_names_resolve_to_one_spelling(dialect: str) -> None:
    from sqlmesh_observability.alerts import read_watermark, write_watermark
    from sqlmesh_observability.logtables import LogTables

    adapter, executed = _adapter(dialect)
    log = LogTables(adapter)
    write_watermark(log, "observability", "prod", (NOW.replace(tzinfo=None), "inv-1"))
    read_watermark(log, "observability", "prod")

    assert any("alert_watermarks" in sql.lower() for sql in executed)
    assert _inconsistent(executed, dialect) == {}


@pytest.mark.parametrize("dialect", ENGINES)
def test_reader_names_resolve_to_one_spelling(dialect: str) -> None:
    """The reads find the tables the writer creates."""
    from sqlmesh_observability import reader
    from sqlmesh_observability.monitors import MonitorSettings
    from sqlmesh_observability.writer import Writer

    adapter, executed = _adapter(dialect)
    writer = Writer(mock.Mock(), "gw", monitors=MonitorSettings(schema=True))
    with mock.patch.object(Writer, "_adapter", return_value=adapter):
        writer.write(_invocation())
    adapter.table_exists = lambda *a, **k: True  # the mock answers every lookup with "no"
    config = mock.Mock()
    config.get_connection.return_value.create_engine_adapter.return_value = adapter
    with (
        mock.patch.object(
            reader, "_resolve_gateway_and_schema", return_value=("gw", "observability")
        ),
        mock.patch.object(reader, "_read_environment_state", return_value=None),
    ):
        reader.load_report_data_for(config, {}, environment="prod")

    reads = [sql for sql in executed if sql.lstrip().upper().startswith("SELECT")]
    assert reads and all("observability" in sql.lower() for sql in reads)
    assert _inconsistent(executed, dialect) == {}


def test_monitor_queries_keep_the_physical_names() -> None:
    """Model tables keep SQLMesh's spelling: its physical schema is a quoted ``sqlmesh__...``."""
    from sqlmesh_observability.monitors import MonitorSettings, ScoreSettings, collect_metrics

    adapter, executed = _adapter()
    invocation = _invocation()
    run = invocation.models[0]
    # The collector stores the physical table as SQLMesh renders it, without quotes.
    run.physical_table = "DB.sqlmesh__OBS.OBS__EVENTS__1"
    run.time_column = "ds"  # as written in the model; the table reports "DS"
    run.columns = (("DS", "DATE"), ("ID", "INT"))
    describe = {"DS": exp.DataType.build("DATE"), "ID": exp.DataType.build("INT")}
    with mock.patch.object(adapter, "columns", return_value=describe):
        rows = collect_metrics(
            invocation, adapter, adapter, MonitorSettings(volume=ScoreSettings())
        )

    assert [r.get("error_message") for r in rows] == [None]
    (count,) = [sql for sql in executed if "COUNT(" in sql.upper()]
    assert '"sqlmesh__OBS"' in count and '"DS"' in count
