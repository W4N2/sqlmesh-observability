"""Writes finished invocations to the package's tables in the warehouse.

One writer thread owns all warehouse I/O. The notification target's end/failure hook submits a
finished :class:`~sqlmesh_observability.collector.Invocation` and waits, bounded, until it is
written. That way a short CLI process persists before it exits, and a long-lived ``sqlmesh ui``
process writes each apply as it finishes. ``atexit`` drains anything left, as a backstop only.
"""

from __future__ import annotations

import atexit
import datetime
import json
import logging
import queue
import threading
import typing as t
from dataclasses import dataclass

from sqlglot import exp

from sqlmesh_observability import monitors
from sqlmesh_observability.logtables import LogTables
from sqlmesh_observability.monitors import MonitorSettings, RecordedSchema

if t.TYPE_CHECKING:
    from sqlmesh.core.config import Config
    from sqlmesh.core.engine_adapter import EngineAdapter

    from sqlmesh_observability.collector import Invocation

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 3  # 2: metrics, schema_columns, schema_changes; 3: time_columns
_INSERT_CHUNK = 500
_DELETE_CHUNK = 100


def _types(**columns: str) -> t.Dict[str, exp.DataType]:
    return {name: exp.DataType.build(kind) for name, kind in columns.items()}


TABLES: t.Dict[str, t.Dict[str, exp.DataType]] = {
    "schema_version": _types(version="INT"),
    "invocations": _types(
        invocation_id="TEXT",
        command="TEXT",
        environment="TEXT",
        plan_id="TEXT",
        started_at="TIMESTAMP",
        finished_at="TIMESTAMP",
        status="TEXT",
        sqlmesh_version="TEXT",
    ),
    "model_runs": _types(
        invocation_id="TEXT",
        model_name="TEXT",
        snapshot_id="TEXT",
        version="TEXT",
        physical_table="TEXT",
        interval_start="TIMESTAMP",
        interval_end="TIMESTAMP",
        batch_index="INT",
        execution_time="TIMESTAMP",
        environment="TEXT",
        audit_only="BOOLEAN",
        status="TEXT",
        duration_ms="BIGINT",
        error_message="TEXT",
    ),
    "audit_results": _types(
        invocation_id="TEXT",
        model_name="TEXT",
        snapshot_id="TEXT",
        version="TEXT",
        physical_table="TEXT",
        environment="TEXT",
        audit_name="TEXT",
        args_json="TEXT",
        interval_start="TIMESTAMP",
        interval_end="TIMESTAMP",
        status="TEXT",
        violation_count="BIGINT",
        blocking="BOOLEAN",
        query_sql="TEXT",
        error_message="TEXT",
    ),
    "audit_samples": _types(
        invocation_id="TEXT",
        model_name="TEXT",
        audit_name="TEXT",
        interval_start="TIMESTAMP",
        row_json="TEXT",
    ),
    "metrics": _types(
        invocation_id="TEXT",
        model_name="TEXT",
        version="TEXT",
        physical_table="TEXT",
        interval_start="TIMESTAMP",
        interval_end="TIMESTAMP",
        metric_name="TEXT",
        column_name="TEXT",  # '' for table-level metrics, never NULL
        metric_value="DOUBLE",
        updated_at="TIMESTAMP",
        error_message="TEXT",
    ),
    "schema_columns": _types(
        invocation_id="TEXT",
        model_name="TEXT",
        snapshot_id="TEXT",
        version="TEXT",
        ordinal="INT",
        column_name="TEXT",
        data_type="TEXT",
        recorded_at="TIMESTAMP",
    ),
    "schema_changes": _types(
        invocation_id="TEXT",
        model_name="TEXT",
        from_snapshot_id="TEXT",
        to_snapshot_id="TEXT",
        from_version="TEXT",
        to_version="TEXT",
        column_name="TEXT",
        change_type="TEXT",
        old_type="TEXT",
        new_type="TEXT",
        recorded_at="TIMESTAMP",
    ),
    "time_columns": _types(
        physical_table="TEXT",
        column_name="TEXT",
        data_type="TEXT",
        recorded_at="TIMESTAMP",
    ),
}
INVOCATION_TABLES = ("invocations", "model_runs", "audit_results", "audit_samples")


def _ms_to_datetime(value: t.Optional[int]) -> t.Optional[datetime.datetime]:
    if value is None:
        return None
    return datetime.datetime.fromtimestamp(value / 1000, tz=datetime.timezone.utc)


class _Literals:
    """Literals for one column, cast only where an engine could infer the wrong type.

    Every value is cast when needed, not always: a run writes thousands of values, and building
    and printing a CAST for each one was most of the writer's time. A NULL, a timestamp, or a
    number going into a column of another numeric type is cast; strings into text, integers into
    integers, floats into doubles, and booleans into booleans are written as plain literals.
    """

    def __init__(self, kind: exp.DataType) -> None:
        self.kind = kind
        self.plain: t.Tuple[type, ...] = ()
        if kind.is_type(*exp.DataType.TEXT_TYPES):
            self.plain = (str,)
        elif kind.is_type(*exp.DataType.INTEGER_TYPES):
            self.plain = (int,)
        elif kind.is_type(exp.DataType.Type.DOUBLE, exp.DataType.Type.FLOAT):
            self.plain = (float,)
        elif kind.is_type(exp.DataType.Type.BOOLEAN):
            self.plain = (bool,)

    def __call__(self, value: t.Any) -> exp.Expression:
        if value is not None and type(value) in self.plain:
            if isinstance(value, bool):
                return exp.Boolean(this=value)
            if isinstance(value, str):
                return exp.Literal.string(value)
            return exp.Literal.number(value)
        return _literal(value, self.kind)


def _literal(value: t.Any, kind: exp.DataType) -> exp.Expression:
    if value is None:
        return exp.cast(exp.null(), kind)
    if isinstance(value, bool):
        return exp.cast(exp.Boolean(this=value), kind)
    if isinstance(value, (int, float)):
        return exp.cast(exp.Literal.number(value), kind)
    if isinstance(value, datetime.datetime):
        if value.tzinfo is not None:
            value = value.astimezone(datetime.timezone.utc).replace(tzinfo=None)
        return exp.cast(exp.Literal.string(value.isoformat(sep=" ")), kind)
    return exp.cast(exp.Literal.string(str(value)), kind)


def _sqlmesh_version() -> str:
    try:
        from sqlmesh import __version__

        return str(__version__)
    except Exception:
        return "unknown"


class Writer:
    def __init__(
        self,
        config: "Config",
        gateway: str,
        schema: str = "observability",
        sample_rows: int = 0,
        flush_timeout: float = 60.0,
        monitors: t.Optional[MonitorSettings] = None,
        console_summary: bool = True,
    ) -> None:
        self.config = config
        self.console_summary = console_summary
        self.monitors = monitors or MonitorSettings()
        self.gateway = gateway
        self.schema = schema
        self.sample_rows = sample_rows
        self.flush_timeout = flush_timeout
        # (invocation, done); an invocation of None is a drain marker.
        self._queue: "queue.Queue[t.Tuple[t.Optional[Invocation], threading.Event]]" = queue.Queue()
        self._thread: t.Optional[threading.Thread] = None
        self._start_lock = threading.Lock()
        self._tables_ready = False
        # Failures recorded on the writer thread, shown by the submitting thread (see warn()).
        self._failures: t.List[t.Tuple[str, str]] = []
        self._warned: t.Set[str] = set()
        self._failures_lock = threading.Lock()
        # News for the plan/run summary, recorded on the writer thread (see summarize()).
        self._news: t.List[News] = []
        atexit.register(self.drain)

    def settings(self) -> t.Tuple[str, str, int, MonitorSettings, bool]:
        return (self.gateway, self.schema, self.sample_rows, self.monitors, self.console_summary)

    # --- Submission ------------------------------------------------------------------------

    def submit_and_wait(self, invocation: "Invocation", timeout: t.Optional[float] = None) -> bool:
        """Queue ``invocation`` and wait until it is written. False if the wait timed out."""
        done = threading.Event()
        self._ensure_thread()
        self._queue.put((invocation, done))
        written = done.wait(self.wait_timeout() if timeout is None else timeout)
        self.warn()
        self.summarize()
        return written

    def wait_timeout(self) -> t.Optional[float]:
        """How long a plan or run waits for its write: ``flush_timeout``, or for as long as the
        write takes when the writer would share SQLMesh's own connection.

        SQLMesh gives every DuckDB or MotherDuck adapter for the same database one shared
        connection. A write still running after the plan stopped waiting would then query on
        SQLMesh's connection from another thread, which breaks SQLMesh's own queries.
        """
        from sqlmesh.core.config.connection import BaseDuckDBConnectionConfig

        try:
            connections = [
                self.config.get_connection(self.gateway),
                self.config.get_connection(),  # the monitors query the default gateway
            ]
        except Exception:
            return self.flush_timeout
        if any(isinstance(c, BaseDuckDBConnectionConfig) for c in connections):
            return None
        return self.flush_timeout

    # --- Failures --------------------------------------------------------------------------

    def _failed(self, what: str, error: BaseException) -> None:
        logger.debug("sqlmesh-observability: %s", what, exc_info=True)
        with self._failures_lock:
            self._failures.append((what, f"{type(error).__name__}: {error}"))

    def warn(self) -> None:
        """Show recorded failures as SQLMesh console warnings, each distinct one once per process.

        Runs never fail because of the package, so without this a broken log (wrong grants, a
        missing schema, an engine quirk) would only show in debug logs and an empty report.
        """
        with self._failures_lock:
            failures, self._failures = self._failures, []
        for what, detail in failures:
            first = detail.strip().splitlines()[0] if detail.strip() else detail
            key = f"{what}: {first}"
            if key in self._warned:
                continue
            self._warned.add(key)
            try:
                from sqlmesh.core.console import get_console

                get_console().log_warning(
                    f"sqlmesh-observability {what} in schema {self.schema}: {_sentence(first)} "
                    "Runs are unaffected.",
                    f"sqlmesh-observability {what} in schema {self.schema}:\n{detail}",
                )
            except Exception:
                logger.warning("sqlmesh-observability %s: %s", what, first)

    def _record_news(self, items: t.Iterable["News"]) -> None:
        with self._failures_lock:
            self._news.extend(items)

    def summarize(self) -> None:
        """Print what the passive monitors found in this invocation, if anything."""
        with self._failures_lock:
            news, self._news = self._news, []
        if not news or not self.console_summary:
            return
        try:
            from sqlmesh.core.console import get_console

            get_console().log_status_update(summary_text(news))
        except Exception:
            logger.debug("sqlmesh-observability: could not print the summary", exc_info=True)

    def drain(self, timeout: float = 30.0) -> None:
        """Wait for queued invocations to be written (``atexit`` backstop)."""
        if self._thread is None or not self._thread.is_alive():
            return
        finished = threading.Event()
        self._queue.put((None, finished))  # set once everything queued before it is processed
        finished.wait(timeout)

    def stop(self) -> None:
        self.drain(timeout=5.0)

    def _ensure_thread(self) -> None:
        with self._start_lock:
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(
                    target=self._run, name="sqlmesh-observability-writer", daemon=True
                )
                self._thread.start()

    def _run(self) -> None:
        while True:
            invocation, done = self._queue.get()
            if invocation is None:
                done.set()
                continue
            try:
                self.write(invocation)
            except Exception as error:
                self._failed("could not write the run log", error)
            finally:
                done.set()

    # --- Writing ---------------------------------------------------------------------------

    def _adapter(self) -> "EngineAdapter":
        return self.config.get_connection(self.gateway).create_engine_adapter()

    def _sample_adapter(self) -> "EngineAdapter":
        return self.config.get_connection().create_engine_adapter()

    def _table(self, name: str) -> exp.Table:
        return exp.to_table(f"{self.schema}.{name}")

    def ensure_tables(self, adapter: LogTables) -> None:
        if self._tables_ready:
            return
        adapter.create_schema(self.schema)
        for name, columns in TABLES.items():
            adapter.create_table(self._table(name), columns)
        version_table = self._table("schema_version")
        row = adapter.fetchone(exp.select("MAX(version)").from_(version_table))
        current = row[0] if row else None
        if current is None or int(current) < SCHEMA_VERSION:
            # Upgrades so far only add tables, which CREATE TABLE IF NOT EXISTS has just done.
            with adapter.transaction():
                adapter.delete_from(version_table, exp.true())
                self._insert(adapter, "schema_version", [{"version": SCHEMA_VERSION}])
        self._tables_ready = True

    def write(self, invocation: "Invocation") -> None:
        """Write one invocation, replacing any rows an earlier write of it left (idempotent)."""
        rows = self._rows(invocation)
        rows["audit_samples"] = self._samples(invocation)
        adapter = self._adapter()
        log = LogTables(adapter)
        self.ensure_tables(log)
        where = exp.column("invocation_id").eq(exp.Literal.string(invocation.invocation_id))
        with log.transaction():
            for name in INVOCATION_TABLES:
                log.delete_from(self._table(name), where)
            for name in INVOCATION_TABLES:
                self._insert(log, name, rows[name])
        # Base rows are committed above; monitors run after, so a slow or failing metric query
        # can lose only metrics.
        if self.monitors.enabled:
            self._write_monitors(invocation, adapter, log)

    # --- Passive monitors -----------------------------------------------------------------------

    def _write_monitors(
        self, invocation: "Invocation", adapter: "EngineAdapter", log: LogTables
    ) -> None:
        """Metrics query model tables through ``adapter``; results go to ``log``."""
        settings = self.monitors
        if settings.collects_metrics:
            try:
                types = monitors.TimeColumnTypes(known=self._time_column_types(log, invocation))
                rows = monitors.collect_metrics(
                    invocation, self._sample_adapter(), adapter, settings, types
                )
                self._replace_metrics(log, rows)
                self._store_time_column_types(log, types.learned)
                if self.console_summary:
                    self._record_news(self._new_anomalies(log, rows))
            except Exception as error:
                self._failed("could not write monitor metrics", error)
        if settings.schema and invocation.schemas:
            try:
                self._write_schemas(invocation, log)
            except Exception as error:
                self._failed("could not write schema changes", error)

    def _time_column_types(
        self, adapter: LogTables, invocation: "Invocation"
    ) -> t.Dict[str, t.Tuple[str, str]]:
        """Stored time column types for the invocation's tables: one query per 500 tables."""
        tables = sorted(
            {r.physical_table for r in invocation.models if r.time_column and r.physical_table}
        )
        found: t.Dict[str, t.Tuple[str, str]] = {}
        for start in range(0, len(tables), _INSERT_CHUNK):
            chunk = tables[start : start + _INSERT_CHUNK]
            query = (
                exp.select("physical_table", "column_name", "data_type")
                .from_(self._table("time_columns"))
                .where(exp.column("physical_table").isin(*(exp.Literal.string(n) for n in chunk)))
            )
            for table, column, kind in adapter.fetchall(query):
                found[str(table)] = (str(column), str(kind))
        return found

    def _store_time_column_types(
        self, adapter: LogTables, learned: t.Mapping[str, t.Tuple[str, str]]
    ) -> None:
        if not learned:
            return
        now = datetime.datetime.now(datetime.timezone.utc)
        rows = [
            {"physical_table": table, "column_name": column, "data_type": kind, "recorded_at": now}
            for table, (column, kind) in sorted(learned.items())
        ]
        where = exp.column("physical_table").isin(*(exp.Literal.string(t) for t in learned))
        with adapter.transaction():
            adapter.delete_from(self._table("time_columns"), where)
            self._insert(adapter, "time_columns", rows)

    def _replace_metrics(self, adapter: LogTables, rows: t.List[t.Dict[str, t.Any]]) -> None:
        """Latest wins per (model, version, interval_start, metric, column)."""
        if not rows:
            return
        groups: t.Dict[t.Tuple[str, str, str, str], t.List[t.Any]] = {}
        for row in rows:
            key = (row["model_name"], row["version"], row["metric_name"], row["column_name"])
            groups.setdefault(key, []).append(row["interval_start"])
        timestamp = TABLES["metrics"]["interval_start"]
        table = self._table("metrics")
        conditions = []
        for (model_name, version, metric_name, column_name), starts in groups.items():
            where = exp.and_(
                exp.column("model_name").eq(exp.Literal.string(model_name)),
                exp.column("version").eq(exp.Literal.string(version)),
                exp.column("metric_name").eq(exp.Literal.string(metric_name)),
                exp.column("column_name").eq(exp.Literal.string(column_name)),
            )
            known = [s for s in starts if s is not None]
            matches: t.List[exp.Expression] = []
            if known:
                matches.append(
                    exp.column("interval_start").isin(*(_literal(s, timestamp) for s in known))
                )
            if len(known) < len(starts):
                matches.append(exp.column("interval_start").is_(exp.null()))
            conditions.append(exp.and_(where, exp.or_(*matches)))
        with adapter.transaction():
            # One DELETE per _DELETE_CHUNK series, not one per series: a run of hundreds of
            # models would otherwise send hundreds of statements.
            for start in range(0, len(conditions), _DELETE_CHUNK):
                adapter.delete_from(table, exp.or_(*conditions[start : start + _DELETE_CHUNK]))
            self._insert(adapter, "metrics", rows)

    def _new_anomalies(
        self, adapter: LogTables, rows: t.List[t.Dict[str, t.Any]]
    ) -> t.List["News"]:
        """Score the intervals this invocation measured against each series' history."""
        from sqlmesh_observability.textfmt import expected_range, number

        fresh: t.Dict[t.Tuple[str, str, str, str], t.Set[datetime.datetime]] = {}
        for row in rows:
            when = monitors._naive_utc(row["interval_start"])
            if when is not None and row.get("metric_value") is not None:
                key = (row["model_name"], row["version"], row["metric_name"], row["column_name"])
                fresh.setdefault(key, set()).add(when)
        if not fresh:
            return []
        names = sorted({key[0] for key in fresh})
        metric_names = sorted({key[2] for key in fresh})
        history: t.Dict[t.Tuple[str, str, str, str], t.Dict[datetime.datetime, t.Any]] = {}
        for start in range(0, len(names), _INSERT_CHUNK):
            chunk = names[start : start + _INSERT_CHUNK]
            query = (
                exp.select(
                    "model_name",
                    "version",
                    "metric_name",
                    "column_name",
                    "interval_start",
                    "metric_value",
                    "updated_at",
                )
                .from_(self._table("metrics"))
                .where(
                    exp.and_(
                        exp.column("model_name").isin(*(exp.Literal.string(n) for n in chunk)),
                        exp.column("metric_name").isin(
                            *(exp.Literal.string(n) for n in metric_names)
                        ),
                    )
                )
            )
            for model_name, version, metric, column, when, value, updated in adapter.fetchall(
                query
            ):
                key = (str(model_name), str(version), str(metric), str(column or ""))
                at = monitors._naive_utc(when)
                if key not in fresh or at is None:
                    continue
                stamp = monitors._naive_utc(updated) or datetime.datetime.min
                by_interval = history.setdefault(key, {})
                if at not in by_interval or stamp > by_interval[at][0]:
                    by_interval[at] = (stamp, None if value is None else float(value))

        news: t.List[News] = []
        for key, by_interval in sorted(history.items()):
            model_name, _, metric, column = key
            settings = self.monitors.score_for(metric)
            ordered = sorted(by_interval.items())
            scored = monitors.score_series([(at, value) for at, (_, value) in ordered], settings)
            label = metric + (f"({column})" if column else "")
            for point in scored:
                if point.anomaly and point.interval_start in fresh[key]:
                    expected = expected_range(point.mean, point.stddev, settings.threshold, metric)
                    news.append(
                        News(
                            kind="anomaly",
                            model_name=model_name,
                            text=f"{label} {number(point.value)} on "
                            f"{point.interval_start:%Y-%m-%d} (expected {expected})",
                        )
                    )
        return news

    def _recorded_schemas(
        self, adapter: LogTables, model_names: t.Iterable[str]
    ) -> t.Dict[str, t.Dict[str, RecordedSchema]]:
        names = sorted(set(model_names))
        query = (
            exp.select(
                "model_name",
                "snapshot_id",
                "version",
                "recorded_at",
                "ordinal",
                "column_name",
                "data_type",
            )
            .from_(self._table("schema_columns"))
            .where(exp.column("model_name").isin(*(exp.Literal.string(n) for n in names)))
            .order_by("model_name", "snapshot_id", "ordinal")
        )
        columns: t.Dict[t.Tuple[str, str], t.List[t.Tuple[str, str]]] = {}
        meta: t.Dict[t.Tuple[str, str], t.Tuple[str, datetime.datetime]] = {}
        for model_name, snapshot_id, version, recorded_at, _, column, kind in adapter.fetchall(
            query
        ):
            key = (str(model_name), str(snapshot_id))
            columns.setdefault(key, []).append((str(column), str(kind)))
            meta[key] = (str(version), monitors._naive_utc(recorded_at) or datetime.datetime.min)
        recorded: t.Dict[str, t.Dict[str, RecordedSchema]] = {}
        for (model_name, snapshot_id), cols in columns.items():
            version, recorded_at = meta[(model_name, snapshot_id)]
            recorded.setdefault(model_name, {})[snapshot_id] = RecordedSchema(
                snapshot_id=snapshot_id,
                version=version,
                recorded_at=recorded_at,
                columns=tuple(cols),
            )
        return recorded

    def _write_schemas(self, invocation: "Invocation", adapter: LogTables) -> None:
        recorded = self._recorded_schemas(adapter, (s.model_name for s in invocation.schemas))
        # A replay of a capture already recorded is compared with its ancestors, not itself.
        for capture in invocation.schemas:
            recorded.get(capture.model_name, {}).pop(capture.snapshot_id, None)
        column_rows, change_rows = monitors.schema_rows(invocation, recorded)
        captures = invocation.schemas
        with adapter.transaction():
            # One DELETE per table and _DELETE_CHUNK captures, not two per captured model.
            for start in range(0, len(captures), _DELETE_CHUNK):
                chunk = captures[start : start + _DELETE_CHUNK]
                for table, column in (
                    ("schema_columns", "snapshot_id"),
                    ("schema_changes", "to_snapshot_id"),
                ):
                    adapter.delete_from(
                        self._table(table),
                        exp.or_(
                            *(
                                exp.and_(
                                    exp.column("model_name").eq(
                                        exp.Literal.string(capture.model_name)
                                    ),
                                    exp.column(column).eq(exp.Literal.string(capture.snapshot_id)),
                                )
                                for capture in chunk
                            )
                        ),
                    )
            self._insert(adapter, "schema_columns", column_rows)
            self._insert(adapter, "schema_changes", change_rows)
        self._record_news(
            News(
                kind="schema",
                model_name=row["model_name"],
                text=f"{row['column_name']} {_change_text(row)}",
            )
            for row in change_rows
        )

    def _insert(self, adapter: LogTables, name: str, rows: t.List[t.Dict[str, t.Any]]) -> None:
        columns = TABLES[name]
        literals = [_Literals(kind) for kind in columns.values()]
        for start in range(0, len(rows), _INSERT_CHUNK):
            chunk = rows[start : start + _INSERT_CHUNK]
            values = [
                tuple(make(row.get(column)) for make, column in zip(literals, columns))
                for row in chunk
            ]
            adapter.insert_values(self._table(name), values, columns)

    def _rows(self, invocation: "Invocation") -> t.Dict[str, t.List[t.Dict[str, t.Any]]]:
        return {
            "invocations": [
                {
                    "invocation_id": invocation.invocation_id,
                    "command": invocation.command,
                    "environment": invocation.environment,
                    "plan_id": invocation.plan_id,
                    "started_at": invocation.started_at,
                    "finished_at": invocation.finished_at,
                    "status": invocation.status,
                    "sqlmesh_version": _sqlmesh_version(),
                }
            ],
            "model_runs": [
                {
                    "invocation_id": m.invocation_id,
                    "model_name": m.model_name,
                    "snapshot_id": m.snapshot_id,
                    "version": m.version,
                    "physical_table": m.physical_table,
                    "interval_start": _ms_to_datetime(m.interval_start),
                    "interval_end": _ms_to_datetime(m.interval_end),
                    "batch_index": m.batch_index,
                    "execution_time": _ms_to_datetime(m.execution_time),
                    "environment": m.environment,
                    "audit_only": m.audit_only,
                    "status": m.status,
                    "duration_ms": m.duration_ms,
                    "error_message": m.error_message,
                }
                for m in invocation.models
            ],
            "audit_results": [
                {
                    "invocation_id": a.invocation_id,
                    "model_name": a.model_name,
                    "snapshot_id": a.snapshot_id,
                    "version": a.version,
                    "physical_table": a.physical_table,
                    "environment": a.environment,
                    "audit_name": a.audit_name,
                    "args_json": a.args_json,
                    "interval_start": _ms_to_datetime(a.interval_start),
                    "interval_end": _ms_to_datetime(a.interval_end),
                    "status": a.status,
                    "violation_count": a.violation_count,
                    "blocking": a.blocking,
                    "query_sql": a.query_sql,
                    "error_message": a.error_message,
                }
                for a in invocation.audits
            ],
        }

    def _samples(self, invocation: "Invocation") -> t.List[t.Dict[str, t.Any]]:
        if self.sample_rows <= 0:
            return []
        failing = [a for a in invocation.audits if a.status == "fail" and a.query_sql]
        if not failing:
            return []
        samples: t.List[t.Dict[str, t.Any]] = []
        adapter = self._sample_adapter()
        for audit in failing:
            try:
                import sqlglot

                query = sqlglot.parse_one(audit.query_sql or "", read=adapter.dialect)
                if not isinstance(query, exp.Query):
                    continue
                limited = exp.select("*").from_(query.subquery("_audit")).limit(self.sample_rows)
                frame = adapter.fetchdf(limited)
            except Exception:
                logger.debug("sqlmesh-observability: sampling failed", exc_info=True)
                continue
            for record in frame.to_dict(orient="records"):
                samples.append(
                    {
                        "invocation_id": audit.invocation_id,
                        "model_name": audit.model_name,
                        "audit_name": audit.audit_name,
                        "interval_start": _ms_to_datetime(audit.interval_start),
                        "row_json": json.dumps(_plain(record), sort_keys=True, default=str),
                    }
                )
        return samples


def _plain(record: t.Mapping[str, t.Any]) -> t.Dict[str, t.Any]:
    """pandas uses NaN/NaT for missing values; store them as JSON null."""
    out: t.Dict[str, t.Any] = {}
    for key, value in record.items():
        try:
            import pandas as pd

            missing = bool(pd.isna(value))
        except (TypeError, ValueError):
            missing = False
        out[str(key)] = None if missing else value
    return out


def _sentence(text: str) -> str:
    """End ``text`` with a full stop unless it already ends in punctuation."""
    text = text.rstrip()
    return text if text.endswith((".", "!", "?")) else f"{text}."


def _change_text(row: t.Mapping[str, t.Any]) -> str:
    if row["change_type"] == "retyped":
        return f"retyped {row['old_type']} → {row['new_type']}"
    if row["change_type"] == "added" and row.get("new_type"):
        return f"added ({row['new_type']})"
    return str(row["change_type"])


@dataclass(frozen=True)
class News:
    """One thing the passive monitors found in an invocation, for the plan/run summary."""

    kind: str  # "anomaly" or "schema"
    model_name: str
    text: str


_SUMMARY_LINES = 10


def summary_text(news: t.Sequence[News]) -> str:
    """Rich markup for the console: a count line, one line per item, and where to look next."""
    from rich.markup import escape

    from sqlmesh_observability.textfmt import short_name

    anomalies = sum(1 for n in news if n.kind == "anomaly")
    changes = len(news) - anomalies
    counts = []
    if anomalies:
        counts.append(f"{anomalies} anomal{'y' if anomalies == 1 else 'ies'}")
    if changes:
        counts.append(f"{changes} schema change{'' if changes == 1 else 's'}")
    ordered = sorted(news, key=lambda n: (n.kind != "anomaly", n.model_name))
    lines = [f"[bold]sqlmesh-observability:[/bold] {', '.join(counts)}"]
    for item in ordered[:_SUMMARY_LINES]:
        mark = "[yellow]⚠[/yellow]" if item.kind == "anomaly" else "[cyan]↻[/cyan]"
        lines.append(
            f"  {mark} [bold]{escape(short_name(item.model_name))}[/bold]  {escape(item.text)}"
        )
    if len(ordered) > _SUMMARY_LINES:
        lines.append(f"  [dim]… and {len(ordered) - _SUMMARY_LINES} more[/dim]")
    models = {short_name(n.model_name) for n in news}
    target = f" {models.pop()}" if len(models) == 1 else ""
    lines.append(f"  [dim]→ sqlmesh-observe status{escape(target)}[/dim]\n")
    return "\n".join(lines)
