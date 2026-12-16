"""``sqlmesh-observe monitor``: one grouped message per owner for new prod issues.

It reads the same scoped data as the report, keeps failed or errored audits and anomalous metric
points that are newer than the environment's watermark and came from an invocation that targeted
the environment, and groups them by model owner from SQLMesh state. It sends each group through
the ``alert_target`` given to ``install()``, or prints it. The watermark in ``alert_watermarks``,
the only table the read side writes, moves only after every send returns.
"""

from __future__ import annotations

import datetime
import typing as t
from dataclasses import asdict, dataclass, field
from pathlib import Path

from sqlglot import exp

from sqlmesh_observability.logtables import LogTables

if t.TYPE_CHECKING:
    from sqlmesh_observability.reader import AuditRecord, ReportData, RunRecord

WATERMARK_TABLE = "alert_watermarks"
WATERMARK_COLUMNS: t.Dict[str, exp.DataType] = {
    "environment": exp.DataType.build("TEXT"),
    "watermark_at": exp.DataType.build("TIMESTAMP"),
    "invocation_id": exp.DataType.build("TEXT"),
    "updated_at": exp.DataType.build("TIMESTAMP"),
}

# Severity order within a message: blocking failures and errors, then warnings, then anomalies.
_BLOCKING, _WARNING, _ANOMALY = 0, 1, 2

Mark = t.Tuple[datetime.datetime, str]  # (invocation finished_at, invocation_id)


@dataclass(frozen=True)
class Alert:
    """One new issue, as plain values: what the target receives in ``alerts=``."""

    kind: str  # "audit", "run", or "anomaly"
    severity: int
    model_name: str
    owner: t.Optional[str]
    signal: str  # audit name with arguments, "model run", "table setup", or metric with column
    interval_start: t.Optional[str]
    # "blocking failure", "non-blocking failure", "audit error", "run error", or "anomaly"
    status: str
    detail: str
    invocation_id: str
    rows: t.Optional[int] = None  # failing rows, for audit failures


@dataclass(frozen=True)
class Issue:
    """Every new interval of one signal on one model with one status, as one line."""

    severity: int
    model_name: str
    signal: str
    status: str
    first: t.Optional[str]  # earliest interval day
    last: t.Optional[str]  # latest interval day
    intervals: int
    rows: t.Optional[int]  # failing rows summed over the intervals
    detail: str  # the latest interval's detail

    @property
    def when(self) -> str:
        first, last = self.first or "-", self.last or "-"
        if self.intervals == 1 or first == last:
            return first
        return f"{first} → {last} ({self.intervals} intervals)"

    @property
    def summary(self) -> str:
        """Rows for audit failures; otherwise the latest detail, marked latest when collapsed."""
        if self.rows is not None:
            return _rows(self.rows)
        if self.status == "run error":  # often several lines; targets get all of them in ``detail``
            return (self.detail.strip().splitlines() or [""])[0]
        if self.detail and self.intervals > 1:
            return f"latest {self.detail}"
        return self.detail

    def line(self) -> str:
        name = self.model_name.replace('"', "")
        parts = [name, self.signal, self.when, self.status]
        return "- " + " · ".join(parts + ([self.summary] if self.summary else []))


def issues(alerts: t.Iterable[Alert]) -> t.List[Issue]:
    """Collapse alerts that differ only by interval, keeping the order of their first alert."""
    collapsed: t.Dict[t.Tuple[str, str, str], t.List[Alert]] = {}
    for alert in alerts:
        collapsed.setdefault((alert.model_name, alert.signal, alert.status), []).append(alert)
    found = []
    for (model_name, signal, status), members in collapsed.items():
        days = sorted(a.interval_start[:10] for a in members if a.interval_start)
        latest = max(members, key=lambda a: (a.interval_start or "", a.invocation_id))
        counts = [a.rows for a in members if a.rows is not None]
        found.append(
            Issue(
                severity=members[0].severity,
                model_name=model_name,
                signal=signal,
                status=status,
                first=days[0] if days else None,
                last=days[-1] if days else None,
                intervals=len(members),
                rows=sum(counts) if counts else None,
                detail=latest.detail,
            )
        )
    return found


@dataclass(frozen=True)
class Group:
    owner: t.Optional[str]
    alerts: t.Tuple[Alert, ...]

    @property
    def failing(self) -> bool:
        return any(a.severity == _BLOCKING for a in self.alerts)

    @property
    def issues(self) -> t.List[Issue]:
        return issues(self.alerts)

    def headline(self, environment: str) -> str:
        found = self.issues
        whom = f"for {self.owner}" if self.owner else "with no owner"
        noun = "issue" if len(found) == 1 else "issues"
        head = f"{len(found)} new {noun} in {environment} {whom}"
        if len(self.alerts) != len(found):
            head += f" ({len(self.alerts)} intervals)"
        return head

    def message(self, environment: str) -> str:
        head = f"sqlmesh-observe: {self.headline(environment)}"
        return "\n".join([head, *(issue.line() for issue in self.issues)])


def _rows(count: t.Optional[int]) -> str:
    if count is None:
        return ""
    return f"{count} row" if count == 1 else f"{count} rows"


def _audit_alert(record: "AuditRecord", owner: t.Optional[str]) -> Alert:
    from sqlmesh_observability.textfmt import args_text

    args = args_text(record.args_json)
    signal = f"{record.audit_name}({args})" if args else record.audit_name
    if record.status == "error":
        status, severity, detail = "audit error", _BLOCKING, record.error_message or ""
    elif record.blocking:
        status, severity, detail = "blocking failure", _BLOCKING, _rows(record.violation_count)
    else:
        status, severity, detail = "non-blocking failure", _WARNING, _rows(record.violation_count)
    rows = None if record.status == "error" else record.violation_count
    return Alert(
        kind="audit",
        severity=severity,
        model_name=record.model_name,
        owner=owner,
        signal=signal,
        interval_start=record.interval_start,
        status=status,
        detail=detail,
        invocation_id=record.invocation_id,
        rows=rows,
    )


def _run_alert(run: "RunRecord", model_name: str, owner: t.Optional[str]) -> Alert:
    from sqlmesh_observability.textfmt import run_signal

    return Alert(
        kind="run",
        severity=_BLOCKING,
        model_name=model_name,
        owner=owner,
        signal=run_signal(run.interval_start),
        interval_start=run.interval_start,
        status="run error",
        detail=run.error_message or "",
        invocation_id=run.invocation_id,
    )


def candidates(data: "ReportData") -> t.List[Alert]:
    """Every failed or errored audit, every other failed model run, and every anomalous point in
    scope, old or new."""
    from sqlmesh_observability.reader import run_failures
    from sqlmesh_observability.textfmt import expected_range as _expected
    from sqlmesh_observability.textfmt import number as _num

    owners = {m.model_name: m.owner for m in data.models}
    found = [_audit_alert(r, owners.get(r.model_name)) for r in data.incidents]
    for model in data.models:
        for run in run_failures(model.runs, model.audits):
            found.append(_run_alert(run, model.model_name, model.owner))
        for series in model.metrics:
            signal = series.metric_name + (f"({series.column_name})" if series.column_name else "")
            for point in series.points:
                if not point.anomaly or not point.invocation_id:
                    continue
                expected = _expected(point.mean, point.stddev, series.threshold, series.metric_name)
                found.append(
                    Alert(
                        kind="anomaly",
                        severity=_ANOMALY,
                        model_name=model.model_name,
                        owner=model.owner,
                        signal=f"{signal} anomaly",
                        interval_start=point.interval_start,
                        status="anomaly",
                        detail=f"{_num(point.value)} (expected {expected})",
                        invocation_id=point.invocation_id,
                    )
                )
    return found


def group(alerts: t.Iterable[Alert]) -> t.List[Group]:
    """One group per owner, ordered by owner with the owner-less group last."""
    by_owner: t.Dict[t.Optional[str], t.List[Alert]] = {}
    for alert in alerts:
        by_owner.setdefault(alert.owner, []).append(alert)
    ordered = sorted(by_owner, key=lambda owner: (owner is None, owner or ""))
    return [
        Group(
            owner=owner,
            alerts=tuple(
                sorted(
                    by_owner[owner],
                    key=lambda a: (
                        a.severity,
                        a.model_name,
                        a.signal,
                        a.interval_start or "",
                        a.invocation_id,
                    ),
                )
            ),
        )
        for owner in ordered
    ]


def _table(schema: str) -> exp.Table:
    return exp.to_table(f"{schema}.{WATERMARK_TABLE}")


def _invocation_marks(
    adapter: LogTables, schema: str, invocation_ids: t.Collection[str]
) -> t.Dict[str, t.Tuple[t.Optional[str], Mark]]:
    """``{invocation_id: (environment, (finished_at or started_at, invocation_id))}``."""
    from sqlmesh_observability.reader import _IN_CHUNK, _naive

    marks: t.Dict[str, t.Tuple[t.Optional[str], Mark]] = {}
    table = exp.to_table(f"{schema}.invocations")
    ids = sorted(set(invocation_ids))
    if not ids or not adapter.table_exists(table):
        return marks
    for start in range(0, len(ids), _IN_CHUNK):
        chunk = ids[start : start + _IN_CHUNK]
        query = (
            exp.select("invocation_id", "environment", "finished_at", "started_at")
            .from_(table)
            .where(exp.column("invocation_id").isin(*(exp.Literal.string(i) for i in chunk)))
        )
        for invocation_id, environment, finished_at, started_at in adapter.fetchall(query):
            when = _naive(finished_at) or _naive(started_at) or datetime.datetime.min
            marks[str(invocation_id)] = (
                None if environment is None else str(environment),
                (when, str(invocation_id)),
            )
    return marks


def read_watermark(adapter: LogTables, schema: str, environment: str) -> t.Optional[Mark]:
    from sqlmesh_observability.reader import _naive

    table = _table(schema)
    if not adapter.table_exists(table):
        return None
    row = adapter.fetchone(
        exp.select("watermark_at", "invocation_id")
        .from_(table)
        .where(exp.column("environment").eq(exp.Literal.string(environment)))
        .order_by(exp.column("watermark_at").desc(), exp.column("invocation_id").desc())
        .limit(1)
    )
    if row is None or row[0] is None:
        return None
    return (_naive(row[0]) or datetime.datetime.min, str(row[1] or ""))


def write_watermark(adapter: LogTables, schema: str, environment: str, mark: Mark) -> None:
    """Replace the environment's watermark row. The read side's only write."""
    from sqlmesh_observability.writer import _literal

    table = _table(schema)
    adapter.create_table(table, WATERMARK_COLUMNS)
    now = datetime.datetime.now(datetime.timezone.utc)
    row = {
        "environment": environment,
        "watermark_at": mark[0],
        "invocation_id": mark[1],
        "updated_at": now,
    }
    values = exp.values(
        [tuple(_literal(row[c], kind) for c, kind in WATERMARK_COLUMNS.items())],
        alias="_rows",
        columns=list(WATERMARK_COLUMNS),
    )
    with adapter.transaction():
        adapter.delete_from(table, exp.column("environment").eq(exp.Literal.string(environment)))
        adapter.insert_append(
            table,
            exp.select(*(exp.column(c) for c in WATERMARK_COLUMNS)).from_(values),
            WATERMARK_COLUMNS,
        )


@dataclass
class Delivery:
    owner: t.Optional[str]
    issues: int
    error: t.Optional[str] = None  # None when sent


@dataclass
class MonitorOutcome:
    """What ``monitor`` found and did, for the CLI to print."""

    environment: str
    gateway: str
    schema: str
    groups: t.List[Group]
    target: t.Optional[str]  # the alert target's class name, or None to print
    dry_run: bool = False
    deliveries: t.List[Delivery] = field(default_factory=list)
    watermark_moved: bool = False

    @property
    def failed(self) -> bool:
        return any(d.error is not None for d in self.deliveries)

    def exit_code(self, fail_on: str = "never") -> int:
        if self.failed:
            return 1
        if fail_on == "any" and self.groups:
            return 1
        if fail_on == "blocking" and any(g.failing for g in self.groups):
            return 1
        return 0


def monitor(
    path: t.Union[str, Path] = ".",
    gateway: t.Optional[str] = None,
    schema: t.Optional[str] = None,
    environment: str = "prod",
    dry_run: bool = False,
) -> MonitorOutcome:
    """Find new issues and send one message per owner through the alert target.

    Without a target nothing is sent: the caller prints the groups. The watermark moves after
    every group is sent (or found, without a target), and never on a dry run.
    """
    from sqlmesh.core.notification_target import NotificationStatus

    from sqlmesh_observability.reader import (
        _load_project_config,
        _resolve_gateway_and_schema,
        load_report_data_for,
    )

    config, settings = _load_project_config(path)
    target = settings.get("alert_target")
    data = load_report_data_for(config, settings, gateway, schema, environment)
    resolved_gateway, resolved_schema = _resolve_gateway_and_schema(
        config, settings, gateway, schema
    )

    adapter = LogTables(config.get_connection(resolved_gateway).create_engine_adapter())
    try:
        found = candidates(data)
        marks = _invocation_marks(adapter, resolved_schema, {a.invocation_id for a in found})
        watermark = read_watermark(adapter, resolved_schema, environment)
        new = [
            a
            for a in found
            if a.invocation_id in marks
            and marks[a.invocation_id][0] == environment
            and (watermark is None or marks[a.invocation_id][1] > watermark)
        ]
        outcome = MonitorOutcome(
            environment=environment,
            gateway=resolved_gateway,
            schema=resolved_schema,
            groups=group(new),
            target=None if target is None else type(target).__name__,
            dry_run=dry_run,
        )
        if not new or dry_run:
            return outcome

        for item in outcome.groups:
            if target is None:
                break
            status = NotificationStatus.FAILURE if item.failing else NotificationStatus.WARNING
            try:
                target.send(
                    status,
                    item.message(environment),
                    owner=item.owner,
                    alerts=[asdict(a) for a in item.alerts],
                    environment=environment,
                )
            except Exception as error:
                outcome.deliveries.append(Delivery(item.owner, len(item.issues), str(error)))
                return outcome
            outcome.deliveries.append(Delivery(item.owner, len(item.issues)))

        write_watermark(
            adapter,
            resolved_schema,
            environment,
            max(marks[a.invocation_id][1] for a in new),
        )
        outcome.watermark_moved = True
        return outcome
    finally:
        adapter.close()


def run_monitor(
    path: t.Union[str, Path] = ".",
    gateway: t.Optional[str] = None,
    schema: t.Optional[str] = None,
    environment: str = "prod",
) -> int:
    """Send (or print) one message per owner for new issues; return the exit code."""
    from sqlmesh_observability import terminal

    outcome = monitor(path, gateway, schema, environment)
    terminal.show_monitor(outcome)
    return outcome.exit_code()
