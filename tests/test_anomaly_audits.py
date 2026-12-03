"""Tests: package-shipped ``volume_anomaly`` / ``freshness_anomaly`` audits.

Each test builds a DuckDB project whose model reads a raw table the test fills day by day, copies
the package audits into ``audits/`` (as ``sqlmesh-observe init-audits`` does), and reads audit
failures through SQLMesh's public ``audit_failure`` notification.
"""

from __future__ import annotations

import datetime
import typing as t
from pathlib import Path

import pytest

if t.TYPE_CHECKING:
    from sqlglot import exp
    from sqlmesh.core.context import Context

MODEL_SQL = """
MODEL (
  name obs.daily,
  kind INCREMENTAL_BY_TIME_RANGE (time_column ds, batch_size 1, batch_concurrency 1),
  cron '@daily',
  start '2024-01-01',
  audits (__AUDITS__)
);

SELECT CAST(ds AS DATE) AS ds, CAST(id AS INT) AS id__EXTRA__
FROM raw.events
WHERE ds BETWEEN @start_ds AND @end_ds
"""

VOLUME = "volume_anomaly(time_column := ds, source := obs.daily)"
FRESHNESS = "freshness_anomaly(time_column := ds, source := obs.daily, warn_after_hours := 36)"

FAILURES: t.List[t.Tuple[str, int, "exp.Query"]] = []


def _recording_target() -> t.Any:
    from sqlmesh.core.notification_target import GenericNotificationTarget

    class AuditFailures(GenericNotificationTarget):
        def notify_audit_failure(self, audit_error: t.Any, *args: t.Any, **kwargs: t.Any) -> None:
            FAILURES.append((audit_error.audit_name, audit_error.count, audit_error.query))

    return AuditFailures(notify_on=["audit_failure"])


class AuditProject:
    def __init__(self, root: Path, audits: str) -> None:
        from sqlmesh.core.config import (
            Config,
            DuckDBConnectionConfig,
            GatewayConfig,
            ModelDefaultsConfig,
        )
        from sqlmesh.core.context import Context

        from sqlmesh_observability.audits import copy_audits

        self.root = root
        (root / "models").mkdir(parents=True)
        self.write_model(audits)
        copy_audits(root)
        config = Config(
            gateways={
                "local": GatewayConfig(
                    connection=DuckDBConnectionConfig(database=str(root / "db.duckdb"))
                )
            },
            default_gateway="local",
            model_defaults=ModelDefaultsConfig(dialect="duckdb"),
        )
        config.notification_targets.append(_recording_target())
        self.context: "Context" = Context(paths=str(root), config=config)
        self.context.engine_adapter.execute("CREATE SCHEMA IF NOT EXISTS raw")
        self.context.engine_adapter.execute("CREATE TABLE raw.events (ds DATE, id INT)")

    def write_model(self, audits: str, extra: str = "") -> None:
        sql = MODEL_SQL.replace("__AUDITS__", audits).replace("__EXTRA__", extra)
        (self.root / "models" / "daily.sql").write_text(sql)

    def add_days(self, first: int, last: int, rows: int) -> None:
        """Insert ``rows`` rows for each day 2024-01-<first>..<last>."""
        for day in range(first, last + 1):
            if rows:
                self.context.engine_adapter.execute(
                    f"INSERT INTO raw.events SELECT DATE '2024-01-{day:02d}', i "
                    f"FROM range({rows}) t(i)"
                )

    def plan(self, execution_time: str) -> None:
        self.context.plan("prod", auto_apply=True, no_prompts=True, execution_time=execution_time)

    def run(self, execution_time: str) -> None:
        self.context.run(execution_time=execution_time)

    def rows(self, query: "exp.Query") -> t.List[t.Tuple[t.Any, ...]]:
        return self.context.engine_adapter.fetchall(query)


@pytest.fixture(autouse=True)
def clear_failures() -> t.Iterator[None]:
    FAILURES.clear()
    yield
    FAILURES.clear()


def _project(tmp_path: Path, audits: str) -> AuditProject:
    return AuditProject(tmp_path / "project", audits)


def _stable_then(tmp_path: Path, audits: str, day16_rows: int) -> AuditProject:
    """15 stable days through a plan, then day 16 with ``day16_rows`` through a run."""
    project = _project(tmp_path, audits)
    project.add_days(1, 15, rows=10)
    project.plan(execution_time="2024-01-16")
    assert FAILURES == [], "stable history must not flag"
    project.add_days(16, 16, rows=day16_rows)
    project.run(execution_time="2024-01-17")
    return project


def _flagged_days(project: AuditProject, name: str) -> t.List[str]:
    days = []
    for audit_name, _, query in FAILURES:
        if audit_name == name:
            days.extend(str(row[0])[:10] for row in project.rows(query))
    return days


# --- volume_anomaly -------------------------------------------------------------------------------


def test_volume_anomaly_audit_flags_spike(tmp_path: Path) -> None:
    project = _stable_then(tmp_path, VOLUME, day16_rows=100)

    assert [(name, count) for name, count, _ in FAILURES] == [("volume_anomaly", 1)]
    assert _flagged_days(project, "volume_anomaly") == ["2024-01-16"]
    # `source :=` resolved to the version's physical table, not the prod view.
    assert _source_tables(FAILURES[0][2]) == {project.context.table_name("obs.daily", prod=True)}


def _source_tables(query: "exp.Query") -> t.Set[str]:
    from sqlglot import exp

    ctes = {cte.alias for cte in query.find_all(exp.CTE)}
    return {
        ".".join(part.name for part in table.parts)
        for table in query.find_all(exp.Table)
        if table.name not in ctes and table.name != "days"
    }


def test_volume_anomaly_audit_flags_zero_rows(tmp_path: Path) -> None:
    project = _stable_then(tmp_path, VOLUME, day16_rows=0)

    assert [(name, count) for name, count, _ in FAILURES] == [("volume_anomaly", 1)]
    assert _flagged_days(project, "volume_anomaly") == ["2024-01-16"]


def test_volume_anomaly_audit_needs_history(tmp_path: Path) -> None:
    project = _project(tmp_path, VOLUME)
    project.add_days(1, 5, rows=10)  # 5 training days < min_buckets (7)
    project.plan(execution_time="2024-01-06")
    project.add_days(6, 6, rows=1000)
    project.run(execution_time="2024-01-07")

    assert FAILURES == []


def test_volume_anomaly_audit_is_non_blocking_by_default(tmp_path: Path) -> None:
    project = _stable_then(tmp_path, VOLUME, day16_rows=100)

    # The run completed: day 16 is in the prod table despite the failure.
    assert project.context.engine_adapter.fetchone("SELECT COUNT(*) FROM obs.daily")[0] == 250


def test_volume_anomaly_audit_blocks_when_blocking(tmp_path: Path) -> None:
    from sqlmesh.utils.errors import PlanError

    blocking = "volume_anomaly(time_column := ds, source := obs.daily, blocking := true)"
    project = _project(tmp_path, blocking)
    project.add_days(1, 15, rows=10)
    project.plan(execution_time="2024-01-16")

    project.add_days(16, 16, rows=100)
    project.write_model(blocking, extra=", 1 AS v")  # breaking change: rebuilds a new version
    project.context.load()
    prod_table = project.context.table_name("obs.daily", prod=True)
    with pytest.raises(PlanError):
        project.plan(execution_time="2024-01-17")

    # The failure came from the new version's table, flagging the spike (not a missing day).
    (name, count, query), *_ = FAILURES
    assert (name, count) == ("volume_anomaly", 1)
    (table,) = _source_tables(query)
    assert table != prod_table and table.startswith("db.sqlmesh__obs.obs__daily__")
    assert project.rows(query)[0][1] == 100

    # Not promoted: prod still serves the previous version (no column v, no day 16).
    columns = project.context.engine_adapter.columns("obs.daily")
    assert "v" not in columns
    assert project.context.engine_adapter.fetchone("SELECT COUNT(*) FROM obs.daily")[0] == 150


@pytest.mark.parametrize(
    ("settings", "day16_rows", "flagged"),
    [
        # Constant history: by default any change is flagged (same as Elementary with >= 10 days).
        ("", 11, True),
        # spike_failure_percent_threshold ignores spikes smaller than that percent of the mean...
        ("spike_failure_percent_threshold := 50", 11, False),
        ("spike_failure_percent_threshold := 50", 100, True),
        # ...but only in its own direction: drops are still judged by the z-score alone.
        ("spike_failure_percent_threshold := 50", 8, True),
        ("drop_failure_percent_threshold := 50", 8, False),
        ("drop_failure_percent_threshold := 50", 0, True),
        ("drop_failure_percent_threshold := 50", 11, True),
        (
            "spike_failure_percent_threshold := 50, drop_failure_percent_threshold := 50",
            11,
            False,
        ),
    ],
)
def test_volume_anomaly_ignore_small_changes(
    tmp_path: Path, settings: str, day16_rows: int, flagged: bool
) -> None:
    """Elementary's ignore_small_changes (spike/drop_failure_percent_threshold), off by default.

    Mirrors elementary-data/dbt-data-reliability macros/edr/tests/test_utils/get_anomaly_query.sql
    ``avg_percent_anomalous_condition`` for anomaly_direction 'both'.
    """
    args = f", {settings}" if settings else ""
    audit = f"volume_anomaly(time_column := ds, source := obs.daily{args})"
    project = _stable_then(tmp_path, audit, day16_rows=day16_rows)

    assert _flagged_days(project, "volume_anomaly") == (["2024-01-16"] if flagged else [])
    if flagged:
        _assert_round_trip(project, FAILURES[0][2])


def _add_date(project: AuditProject, day: datetime.date, rows: int) -> None:
    if rows:
        project.context.engine_adapter.execute(
            f"INSERT INTO raw.events SELECT DATE '{day.isoformat()}', i FROM range({rows}) t(i)"
        )


def _run_days(project: AuditProject, first: int, last: int) -> None:
    for day in range(first, last + 1):
        project.run(execution_time=f"2024-01-{day + 1:02d}")


def test_volume_anomaly_keeps_flagging_a_source_that_stopped(tmp_path: Path) -> None:
    """Replay finding: the empty days became their own history and the audit went quiet."""
    project = _project(tmp_path, VOLUME)
    project.add_days(1, 15, rows=10)
    project.plan(execution_time="2024-01-16")
    _run_days(project, 16, 26)

    # Flagged while at least min_buckets (7) days of the 14-day window are from before the gap.
    assert _flagged_days(project, "volume_anomaly") == [f"2024-01-{d}" for d in range(16, 24)]


def test_volume_anomaly_does_not_flag_the_weekends_of_a_weekday_only_table(
    tmp_path: Path,
) -> None:
    import datetime

    project = _project(tmp_path, VOLUME)
    for offset in range(31):  # 2024-01-01 is a Monday
        day = datetime.date(2024, 1, 1) + datetime.timedelta(days=offset)
        _add_date(project, day, 0 if day.weekday() >= 5 else 10)
    project.plan(execution_time="2024-02-01")

    assert FAILURES == []


def test_volume_anomaly_ignores_a_one_percent_change_by_default(tmp_path: Path) -> None:
    """A table that rarely changes size must not be flagged each time it grows by a row."""
    project = _project(tmp_path, VOLUME)
    project.add_days(1, 15, rows=200)
    project.plan(execution_time="2024-01-16")
    project.add_days(16, 16, rows=201)
    project.run(execution_time="2024-01-17")

    assert FAILURES == []


def _weekly(tmp_path: Path, audit: str, tuesday_rows: int) -> AuditProject:
    """Four weeks of 100 rows on weekdays and 50 on weekends, then Tuesday 2024-01-30."""
    import datetime

    project = _project(tmp_path, audit)
    for offset in range(29):
        day = datetime.date(2024, 1, 1) + datetime.timedelta(days=offset)
        _add_date(project, day, 50 if day.weekday() >= 5 else 100)
    project.plan(execution_time="2024-01-30")
    assert FAILURES == [], "weekends are normal here"
    _add_date(project, datetime.date(2024, 1, 30), tuesday_rows)
    project.run(execution_time="2024-01-31")
    return project


def test_volume_anomaly_misses_a_weekday_drop_hidden_by_quiet_weekends(tmp_path: Path) -> None:
    assert _flagged_days(_weekly(tmp_path, VOLUME, 60), "volume_anomaly") == []


def test_volume_anomaly_day_of_week_compares_with_the_same_weekday(tmp_path: Path) -> None:
    audit = (
        "volume_anomaly(time_column := ds, source := obs.daily, seasonality := 'day_of_week', "
        "training_days := 4, min_buckets := 3)"
    )
    project = _weekly(tmp_path, audit, 60)
    assert _flagged_days(project, "volume_anomaly") == ["2024-01-30"]
    _assert_round_trip(project, FAILURES[0][2])


# --- freshness_anomaly ----------------------------------------------------------------------------


def test_freshness_anomaly_audit(tmp_path: Path) -> None:
    project = _project(tmp_path, FRESHNESS)
    project.add_days(1, 5, rows=10)
    project.plan(execution_time="2024-01-06")
    assert FAILURES == [], "a backfill whose data is current for each interval is fresh"

    project.run(execution_time="2024-01-09")  # no new rows for 06..08

    assert FAILURES and {name for name, _, _ in FAILURES} == {"freshness_anomaly"}
    assert all(count == 1 for _, count, _ in FAILURES)
    (row,) = project.rows(FAILURES[0][2])
    assert str(row[0]).startswith("2024-01-05")  # the latest data it found


# --- Portability ----------------------------------------------------------------------------------


def _assert_round_trip(project: AuditProject, query: "exp.Query") -> None:
    import sqlglot

    def rows(sql: t.Any) -> t.List[str]:  # audits have no ORDER BY, so compare as a multiset
        return sorted(map(repr, project.context.engine_adapter.fetchall(sql)))

    expected = rows(query)
    assert expected, "round trip needs a query that returns rows"
    for dialect in ("snowflake", "bigquery"):
        sql = query.sql(dialect=dialect, unsupported_level=sqlglot.ErrorLevel.RAISE)
        parsed = sqlglot.parse_one(sql, read=dialect)
        back = parsed.sql(dialect="duckdb", unsupported_level=sqlglot.ErrorLevel.RAISE)
        assert rows(back) == expected, (dialect, sql)


FULL_MODEL_SQL = """
MODEL (
  name obs.snapshot,
  kind FULL,
  start '2024-01-01',
  audits (freshness_anomaly(time_column := ds, source := obs.snapshot, warn_after_hours := 36))
);

SELECT CAST(ds AS DATE) AS ds, CAST(id AS INT) AS id FROM raw.events
"""


@pytest.mark.parametrize(("last_day", "flagged"), [(5, False), (3, True)])
def test_freshness_anomaly_works_on_a_full_model(
    tmp_path: Path, last_day: int, flagged: bool
) -> None:
    """A FULL model has no interval, so @end_ts is undefined there; the audit must still run."""
    project = _project(tmp_path, FRESHNESS)
    (project.root / "models" / "daily.sql").unlink()
    (project.root / "models" / "snapshot.sql").write_text(FULL_MODEL_SQL)
    project.context.load()
    project.add_days(1, last_day, rows=10)
    project.plan(execution_time="2024-01-06")
    assert [name for name, _, _ in FAILURES] == (["freshness_anomaly"] if flagged else [])


def test_volume_anomaly_audit_transpiles(tmp_path: Path) -> None:
    project = _stable_then(tmp_path, VOLUME, day16_rows=100)
    _assert_round_trip(project, FAILURES[0][2])


def test_freshness_anomaly_audit_transpiles(tmp_path: Path) -> None:
    project = _project(tmp_path, FRESHNESS)
    project.add_days(1, 5, rows=10)
    project.plan(execution_time="2024-01-06")
    project.run(execution_time="2024-01-09")
    _assert_round_trip(project, FAILURES[0][2])


@pytest.mark.parametrize("dialect", ["snowflake", "bigquery"])
def test_audits_render_in_other_project_dialects(tmp_path: Path, dialect: str) -> None:
    """The audit text parses in the project's dialect. Render it as a Snowflake or BigQuery
    project would; the result parses back and names the model with that dialect's normalization."""
    import sqlglot
    from sqlglot import exp
    from sqlmesh.core.config import (
        Config,
        DuckDBConnectionConfig,
        GatewayConfig,
        ModelDefaultsConfig,
    )
    from sqlmesh.core.context import Context

    from sqlmesh_observability.audits import copy_audits

    root = tmp_path / "project"
    (root / "models").mkdir(parents=True)
    (root / "models" / "daily.sql").write_text(
        MODEL_SQL.replace(
            "__AUDITS__",
            "volume_anomaly(time_column := ds, source := obs.daily, "
            "spike_failure_percent_threshold := 50, drop_failure_percent_threshold := 20), "
            "column_anomaly(column := id, metric := null_rate, time_column := ds, "
            "source := obs.daily), " + FRESHNESS + ", " + RELATIONSHIPS + ", "
            "row_count_matches(to := raw.events, "
            "to_condition := ds BETWEEN @start_ds AND @end_ds), " + DIMENSION,
        ).replace("__EXTRA__", "")
    )
    copy_audits(root)
    config = Config(
        gateways={"local": GatewayConfig(connection=DuckDBConnectionConfig())},
        default_gateway="local",
        model_defaults=ModelDefaultsConfig(dialect=dialect),
    )
    context = Context(paths=str(root), config=config, load=True)
    model = context.get_model("obs.daily")
    expected = exp.to_table(model.fqn, dialect=dialect).name

    rendered = {
        audit.name: model.render_audit_query(
            audit, start="2024-01-16", end="2024-01-16", execution_time="2024-01-17", **args
        )
        for audit, args in model.audits_with_args
    }
    assert set(rendered) == {
        "volume_anomaly",
        "column_anomaly",
        "freshness_anomaly",
        "relationships",
        "row_count_matches",
        "dimension_anomaly",
    }
    for query in rendered.values():
        sql = query.sql(dialect=dialect, unsupported_level=sqlglot.ErrorLevel.RAISE)
        sqlglot.parse_one(sql, read=dialect)
        assert expected in {table.name for table in query.find_all(exp.Table)}


@pytest.mark.parametrize("dialect", ["duckdb", "snowflake", "bigquery"])
def test_unset_percent_thresholds_never_divide_a_literal_null(tmp_path: Path, dialect: str) -> None:
    """BigQuery rejects ``NULL / 100.0`` ("Operands of / cannot be literal NULL"), which the
    optional percent thresholds rendered to when unset. They are cast before dividing."""
    from sqlglot import exp
    from sqlmesh.core.config import (
        Config,
        DuckDBConnectionConfig,
        GatewayConfig,
        ModelDefaultsConfig,
    )
    from sqlmesh.core.context import Context

    from sqlmesh_observability.audits import copy_audits

    root = tmp_path / "project"
    (root / "models").mkdir(parents=True)
    (root / "models" / "daily.sql").write_text(
        MODEL_SQL.replace(
            "__AUDITS__",
            "volume_anomaly(time_column := ds, source := obs.daily), "
            "column_anomaly(column := id, metric := null_rate, time_column := ds, "
            "source := obs.daily)",
        ).replace("__EXTRA__", "")
    )
    copy_audits(root)
    config = Config(
        gateways={"local": GatewayConfig(connection=DuckDBConnectionConfig())},
        default_gateway="local",
        model_defaults=ModelDefaultsConfig(dialect=dialect),
    )
    model = Context(paths=str(root), config=config, load=True).get_model("obs.daily")
    for audit, args in model.audits_with_args:
        query = model.render_audit_query(
            audit, start="2024-01-16", end="2024-01-16", execution_time="2024-01-17", **args
        )
        divides_null = [
            d.sql(dialect)
            for d in query.find_all(exp.Div)
            if isinstance(d.this, exp.Null) or isinstance(d.expression, exp.Null)
        ]
        assert divides_null == [], audit.name


# --- init-audits ----------------------------------------------------------------------------------


def test_init_audits_copies_and_protects_edits(tmp_path: Path) -> None:
    from importlib import resources

    from sqlmesh_observability.cli import main

    shipped = resources.files("sqlmesh_observability.audits")
    names = sorted(p.name for p in shipped.iterdir() if p.name.endswith(".sql"))
    assert names == [
        "column_anomaly.sql",
        "dimension_anomaly.sql",
        "freshness_anomaly.sql",
        "relationships.sql",
        "row_count_matches.sql",
        "volume_anomaly.sql",
    ]

    assert main(["init-audits", "--path", str(tmp_path)]) == 0
    for name in names:
        assert (tmp_path / "audits" / name).read_text() == (shipped / name).read_text()
    macros = tmp_path / "macros" / "observability_audits.py"
    assert macros.read_text() == (shipped / "macros.py").read_text()

    edited = tmp_path / "audits" / "volume_anomaly.sql"
    edited.write_text("-- my edit\n")
    assert main(["init-audits", "--path", str(tmp_path)]) != 0
    assert edited.read_text() == "-- my edit\n"

    assert main(["init-audits", "--path", str(tmp_path), "--force"]) == 0
    assert edited.read_text() == (shipped / "volume_anomaly.sql").read_text()


# --- relationships ------------------------------------------------------------------------------

RELATIONSHIPS = "relationships(column := id, to := raw.users, field := user_id)"


def _with_users(tmp_path: Path, audits: str, user_ids: t.Iterable[int]) -> AuditProject:
    project = _project(tmp_path, audits)
    project.context.engine_adapter.execute("CREATE TABLE raw.users (user_id INT)")
    for user_id in user_ids:
        project.context.engine_adapter.execute(f"INSERT INTO raw.users VALUES ({user_id})")
    return project


def test_relationships_passes_when_every_key_exists(tmp_path: Path) -> None:
    project = _with_users(tmp_path, RELATIONSHIPS, range(10))
    project.add_days(1, 3, rows=10)
    project.plan(execution_time="2024-01-04")
    assert FAILURES == []


def test_relationships_returns_the_orphan_rows_of_the_interval(tmp_path: Path) -> None:
    from sqlmesh.utils.errors import PlanError

    project = _with_users(tmp_path, RELATIONSHIPS, range(5))
    project.add_days(1, 1, rows=5)
    project.plan(execution_time="2024-01-02")
    assert FAILURES == []

    project.add_days(2, 2, rows=8)  # ids 5, 6, 7 have no user
    with pytest.raises(PlanError):  # blocking by default, like dbt's relationships test
        project.plan(execution_time="2024-01-03")
    ((name, count, query),) = FAILURES
    assert name == "relationships" and count == 3
    rows = project.rows(query)
    assert sorted(row[1] for row in rows) == [5, 6, 7]
    assert {str(row[0])[:10] for row in rows} == {"2024-01-02"}, "only the processed interval"


def test_relationships_ignores_null_keys_and_can_be_non_blocking(tmp_path: Path) -> None:
    audit = "relationships(column := id, to := raw.users, field := user_id, blocking := false)"
    project = _with_users(tmp_path, audit, [0])
    project.context.engine_adapter.execute(
        "INSERT INTO raw.events VALUES (DATE '2024-01-01', NULL), (DATE '2024-01-01', 0)"
    )
    project.plan(execution_time="2024-01-02")
    assert FAILURES == []

    project.add_days(2, 2, rows=2)  # id 1 has no user
    project.run(execution_time="2024-01-03")  # non-blocking: the run goes on
    assert [(name, count) for name, count, _ in FAILURES] == [("relationships", 1)]


def test_relationships_transpiles(tmp_path: Path) -> None:
    project = _with_users(
        tmp_path,
        "relationships(column := id, to := raw.users, field := user_id, blocking := false)",
        [0],
    )
    project.add_days(1, 1, rows=3)
    project.plan(execution_time="2024-01-02")
    _assert_round_trip(project, FAILURES[0][2])


def test_relationships_conditions_filter_both_sides(tmp_path: Path) -> None:
    project = _with_users(
        tmp_path,
        "relationships(column := id, to := raw.users, field := user_id, "
        "blocking := false, condition := id < 3, to_condition := user_id <> 1)",
        [0, 1, 2],
    )
    project.add_days(1, 1, rows=5)  # ids 3, 4 are skipped by condition; user 1 is excluded
    project.plan(execution_time="2024-01-02")
    ((name, count, query),) = FAILURES
    assert name == "relationships" and count == 1
    assert [row[1] for row in project.rows(query)] == [1]


# --- row_count_matches --------------------------------------------------------------------------


def _row_count_project(tmp_path: Path, audit: str) -> AuditProject:
    project = _project(tmp_path, audit)
    project.context.engine_adapter.execute("CREATE TABLE raw.copy (ds DATE, id INT)")
    return project


def _copy_days(project: AuditProject, first: int, last: int, rows: int) -> None:
    for day in range(first, last + 1):
        project.context.engine_adapter.execute(
            f"INSERT INTO raw.copy SELECT DATE '2024-01-{day:02d}', i FROM range({rows}) t(i)"
        )


SCOPED = "to_condition := ds BETWEEN @start_ds AND @end_ds"


def test_row_count_matches_compares_the_interval_with_a_scoped_table(tmp_path: Path) -> None:
    project = _row_count_project(
        tmp_path, f"row_count_matches(to := raw.copy, {SCOPED}, blocking := false)"
    )
    project.add_days(1, 3, rows=10)
    _copy_days(project, 1, 2, rows=10)
    _copy_days(project, 3, 3, rows=12)  # day 3 lost 2 rows on the way
    project.plan(execution_time="2024-01-04")
    ((name, count, query),) = FAILURES
    assert name == "row_count_matches" and count == 1
    assert project.rows(query) == [(10, 12)]


def test_row_count_matches_tolerance(tmp_path: Path) -> None:
    audit = f"row_count_matches(to := raw.copy, {SCOPED}, tolerance_percent := 25)"
    project = _row_count_project(tmp_path, audit)
    project.add_days(1, 1, rows=10)
    _copy_days(project, 1, 1, rows=12)  # 2 of 12 is under 25%
    project.plan(execution_time="2024-01-02")
    assert FAILURES == []


def test_row_count_matches_is_blocking_by_default(tmp_path: Path) -> None:
    from sqlmesh.utils.errors import PlanError

    project = _row_count_project(tmp_path, f"row_count_matches(to := raw.copy, {SCOPED})")
    project.add_days(1, 1, rows=10)
    with pytest.raises(PlanError):  # raw.copy is empty
        project.plan(execution_time="2024-01-02")


def test_row_count_matches_transpiles(tmp_path: Path) -> None:
    project = _row_count_project(
        tmp_path,
        f"row_count_matches(to := raw.copy, {SCOPED}, tolerance_percent := 5, blocking := false)",
    )
    project.add_days(1, 1, rows=10)
    project.plan(execution_time="2024-01-02")
    _assert_round_trip(project, FAILURES[0][2])


# --- dimension_anomaly --------------------------------------------------------------------------

DIMENSION = "dimension_anomaly(dimension := id, time_column := ds, source := obs.daily)"


def _insert(project: AuditProject, day: int, value: int, rows: int) -> None:
    project.context.engine_adapter.execute(
        f"INSERT INTO raw.events SELECT DATE '2024-01-{day:02d}', {value} FROM range({rows}) t(i)"
    )


def _segments(tmp_path: Path, audits: str, day16: t.Dict[int, int]) -> AuditProject:
    """Values 0 and 1 at 10 rows a day for 15 days, then ``day16`` rows per value."""
    project = _project(tmp_path, audits)
    for day in range(1, 16):
        _insert(project, day, 0, 10)
        _insert(project, day, 1, 10)
    project.plan(execution_time="2024-01-16")
    assert FAILURES == [], "stable segments must not flag"
    for value, rows in day16.items():
        _insert(project, 16, value, rows)
    project.run(execution_time="2024-01-17")
    return project


def _flagged_segments(project: AuditProject) -> t.List[t.Tuple[str, str, int]]:
    found = []
    for name, _, query in FAILURES:
        if name == "dimension_anomaly":
            found += [(str(r[0])[:10], str(r[1]), int(r[2])) for r in project.rows(query)]
    return sorted(found)


def test_dimension_anomaly_finds_a_segment_that_vanished(tmp_path: Path) -> None:
    project = _segments(tmp_path, f"{DIMENSION}, {VOLUME}", {0: 20})  # total unchanged
    assert _flagged_segments(project) == [("2024-01-16", "0", 20), ("2024-01-16", "1", 0)]
    assert "volume_anomaly" not in {name for name, _, _ in FAILURES}


def test_dimension_anomaly_scores_only_the_largest_values(tmp_path: Path) -> None:
    audit = DIMENSION.replace("source := obs.daily", "source := obs.daily, max_dimensions := 1")
    project = _project(tmp_path, audit)
    for day in range(1, 16):
        _insert(project, day, 0, 10)
        _insert(project, day, 1, 5)
    project.plan(execution_time="2024-01-16")
    _insert(project, 16, 0, 10)  # value 1 vanishes, but only value 0 is scored
    project.run(execution_time="2024-01-17")
    assert _flagged_segments(project) == []


def test_dimension_anomaly_needs_history(tmp_path: Path) -> None:
    project = _project(tmp_path, DIMENSION)
    for day in range(1, 4):
        _insert(project, day, 0, 10)
    project.plan(execution_time="2024-01-04")
    _insert(project, 4, 0, 500)
    project.run(execution_time="2024-01-05")
    assert FAILURES == []


def test_dimension_anomaly_transpiles(tmp_path: Path) -> None:
    project = _segments(tmp_path, DIMENSION, {0: 20})
    _assert_round_trip(project, FAILURES[0][2])


def test_dimension_anomaly_min_rows_skips_rare_values(tmp_path: Path) -> None:
    """Replay finding: values averaging a few rows a day flagged on most noisy days."""

    def project_with(audit: str, root: str) -> AuditProject:
        project = _project(tmp_path / root, audit)
        for day in range(1, 16):
            _insert(project, day, 0, 10)
            _insert(project, day, 1, 2 + day % 2)  # a rare value: 2 or 3 rows a day
        project.plan(execution_time="2024-01-16")
        _insert(project, 16, 0, 10)
        _insert(project, 16, 1, 7)
        project.run(execution_time="2024-01-17")
        return project

    noisy = project_with(DIMENSION, "noisy")
    assert _flagged_segments(noisy) == [("2024-01-16", "1", 7)]
    FAILURES.clear()
    quiet = project_with(DIMENSION.replace("obs.daily)", "obs.daily, min_rows := 5)"), "quiet")
    assert _flagged_segments(quiet) == []


def _weekly_values(tmp_path: Path, audit: str) -> AuditProject:
    """Value 100 on weekdays and 50 on weekends for four weeks, then 60 on Tuesday 2024-01-30."""
    import datetime

    project = _project(tmp_path, audit)
    for day in range(1, 30):
        weekend = datetime.date(2024, 1, day).weekday() >= 5
        _insert(project, day, 50 if weekend else 100, 50 if weekend else 100)
    project.plan(execution_time="2024-01-30")
    assert FAILURES == [], "weekends are normal here"
    _insert(project, 30, 60, 60)
    project.run(execution_time="2024-01-31")
    return project


WEEKLY = "seasonality := 'day_of_week', training_days := 4, min_buckets := 3"


@pytest.mark.parametrize("weekly", [False, True])
def test_dimension_anomaly_day_of_week(tmp_path: Path, weekly: bool) -> None:
    audit = "dimension_anomaly(dimension := 1, time_column := ds, source := obs.daily"
    project = _weekly_values(tmp_path, audit + (f", {WEEKLY})" if weekly else ")"))
    assert _flagged_segments(project) == ([("2024-01-30", "1", 60)] if weekly else [])
    if weekly:
        _assert_round_trip(project, FAILURES[0][2])


@pytest.mark.parametrize("weekly", [False, True])
def test_column_anomaly_day_of_week(tmp_path: Path, weekly: bool) -> None:
    audit = "column_anomaly(column := id, metric := mean, time_column := ds, source := obs.daily"
    project = _weekly_values(tmp_path, audit + (f", {WEEKLY})" if weekly else ")"))
    assert _flagged_days(project, "column_anomaly") == (["2024-01-30"] if weekly else [])
    if weekly:
        _assert_round_trip(project, FAILURES[0][2])
