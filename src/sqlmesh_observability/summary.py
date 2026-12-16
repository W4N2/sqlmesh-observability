"""Plain-data health summaries for the terminal: ``sqlmesh-observe status`` and ``report``.

Everything here is built from :class:`~sqlmesh_observability.reader.ReportData` and returns plain
values, so the terminal renderer and ``--json`` show the same thing.
"""

from __future__ import annotations

import typing as t
from dataclasses import dataclass

from sqlmesh_observability.alerts import Alert, Issue, issues
from sqlmesh_observability.textfmt import args_text, expected_range, number, short_name

if t.TYPE_CHECKING:
    from sqlmesh_observability.reader import (
        AuditRecord,
        InvocationRecord,
        MetricSeries,
        ModelReport,
        ReportData,
    )

FAIL_ON = ("blocking", "any", "never")


@dataclass(frozen=True)
class Health:
    environment: str
    gateway: str
    schema: str
    state_available: bool
    counts: t.Dict[str, int]  # fail, warn, pass
    last_run: t.Optional["InvocationRecord"]
    issues: t.Tuple[Issue, ...]  # blocking first, then warnings, then anomalies

    def exit_code(self, fail_on: str) -> int:
        return _exit_code(self.counts, fail_on)


def _exit_code(counts: t.Mapping[str, int], fail_on: str) -> int:
    if fail_on == "never":
        return 0
    if counts.get("fail"):
        return 1
    return 1 if fail_on == "any" and counts.get("warn") else 0


def model_status(model: "ModelReport") -> str:
    from sqlmesh_observability.payload import model_status as status

    return status(model)


def _audit_alerts(model: "ModelReport", audits: t.Iterable["AuditRecord"]) -> t.List[Alert]:
    from sqlmesh_observability.alerts import _audit_alert

    return [_audit_alert(audit, model.owner) for audit in audits]


def _run_alerts(model: "ModelReport") -> t.List[Alert]:
    from sqlmesh_observability.alerts import _run_alert

    return [_run_alert(run, model.model_name, model.owner) for run in model.open_run_failures]


def _anomaly_alerts(model: "ModelReport") -> t.List[Alert]:
    from sqlmesh_observability.alerts import _ANOMALY

    found = []
    for series in model.metrics:
        if not series.points or not series.points[-1].anomaly:
            continue
        point = series.points[-1]
        expected = expected_range(point.mean, point.stddev, series.threshold, series.metric_name)
        found.append(
            Alert(
                kind="anomaly",
                severity=_ANOMALY,
                model_name=model.model_name,
                owner=model.owner,
                signal=_metric_signal(series) + " anomaly",
                interval_start=point.interval_start,
                status="anomaly",
                detail=f"{number(point.value)} (expected {expected})",
                invocation_id=point.invocation_id or "",
            )
        )
    return found


def _metric_signal(series: "MetricSeries") -> str:
    column = f"({series.column_name})" if series.column_name else ""
    return series.metric_name + column


def open_issues(models: t.Iterable["ModelReport"]) -> t.List[Issue]:
    """Current problems: failed runs and latest failing audits per interval, and latest-point
    anomalies."""
    alerts: t.List[Alert] = []
    for model in models:
        alerts += _run_alerts(model)
        alerts += _audit_alerts(model, model.failing_blocking_audits)
        alerts += _audit_alerts(model, model.warning_audits)
        alerts += _anomaly_alerts(model)
    found = issues(alerts)
    return sorted(found, key=lambda i: (i.severity, i.model_name, i.signal))


def health(data: "ReportData") -> Health:
    counts = {"fail": 0, "warn": 0, "pass": 0}
    for model in data.models:
        counts[model_status(model)] += 1
    return Health(
        environment=data.environment,
        gateway=data.gateway,
        schema=data.schema,
        state_available=data.state_available,
        counts=counts,
        last_run=data.invocations[0] if data.invocations else None,
        issues=tuple(open_issues(data.models)),
    )


# --- One model ------------------------------------------------------------------------------------


class ModelNotFound(LookupError):
    def __init__(self, wanted: str, suggestions: t.Sequence[str]) -> None:
        self.wanted = wanted
        self.suggestions = tuple(suggestions)
        super().__init__(wanted)


def find_model(data: "ReportData", wanted: str) -> "ModelReport":
    """Match a full name, a name without its catalog, or the bare table name, ignoring quotes."""
    target = wanted.replace('"', "").lower()
    names = {model.model_name: short_name(model.model_name).lower() for model in data.models}
    for level in (0, 1, 2):
        matches = [
            model
            for model in data.models
            if ".".join(names[model.model_name].split(".")[level:]) == target
        ]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            raise ModelNotFound(wanted, [short_name(m.model_name) for m in matches])
    close = [short_name(m.model_name) for m in data.models if target in names[m.model_name]]
    return_names = close or [short_name(m.model_name) for m in data.models]
    raise ModelNotFound(wanted, return_names[:10])


@dataclass(frozen=True)
class AuditLine:
    audit: str  # name with arguments
    status: str  # pass, warn, fail, error
    blocking: t.Optional[bool]
    last_interval: t.Optional[str]
    rows: t.Optional[int]
    failing_intervals: int


@dataclass(frozen=True)
class MetricLine:
    metric: str
    latest: t.Optional[float]
    expected: str
    anomaly: bool
    interval: t.Optional[str]
    values: t.Tuple[t.Optional[float], ...]  # oldest first, for a sparkline


@dataclass(frozen=True)
class ModelDetail:
    name: str
    owner: t.Optional[str]
    status: str
    columns: int
    audits: t.Tuple[AuditLine, ...]
    metrics: t.Tuple[MetricLine, ...]
    runs: t.Tuple[t.Tuple[t.Optional[str], t.Optional[str], t.Optional[int], t.Optional[str]], ...]
    schema_changes: t.Tuple[t.Tuple[t.Optional[str], str, str], ...]  # (recorded, column, change)
    issues: t.Tuple[Issue, ...]

    def exit_code(self, fail_on: str) -> int:
        return _exit_code({self.status: 1}, fail_on)


def _audit_state(audit: "AuditRecord") -> str:
    if audit.status == "error":
        return "error"
    if audit.status == "fail":
        return "fail" if audit.blocking else "warn"
    return audit.status


def detail(model: "ModelReport", runs: int = 10, points: int = 30) -> ModelDetail:
    from sqlmesh_observability.reader import audit_key

    by_use: t.Dict[t.Tuple[str, str], t.List["AuditRecord"]] = {}
    for audit in model.audits:
        by_use.setdefault((audit.audit_name, audit.args_json or ""), []).append(audit)
    audits = []
    for (name, args_json), records in sorted(by_use.items()):
        latest: t.Dict[t.Any, "AuditRecord"] = {}
        for record in records:
            key = audit_key(record)
            if key not in latest or (record.started_at or "") > (latest[key].started_at or ""):
                latest[key] = record
        newest = max(latest.values(), key=lambda r: (r.interval_start or "", r.started_at or ""))
        failing = [r for r in latest.values() if r.status in ("fail", "error")]
        worst = min(
            (_audit_state(r) for r in latest.values()),
            key=["error", "fail", "warn", "pass", "skip"].index,
            default="pass",
        )
        args = args_text(args_json)
        audits.append(
            AuditLine(
                audit=f"{name}({args})" if args else name,
                status=worst,
                blocking=newest.blocking,
                last_interval=(newest.interval_start or "")[:10] or None,
                rows=newest.violation_count,
                failing_intervals=len(failing),
            )
        )
    metrics = []
    for series in model.metrics:
        last = series.points[-1] if series.points else None
        metrics.append(
            MetricLine(
                metric=_metric_signal(series),
                latest=last.value if last else None,
                expected=expected_range(
                    last.mean, last.stddev, series.threshold, series.metric_name
                )
                if last
                else "-",
                anomaly=bool(last and last.anomaly),
                interval=(last.interval_start[:10] if last else None),
                values=tuple(p.value for p in series.points[-points:]),
            )
        )
    recent = [
        ((r.interval_start or "")[:10] or None, r.status, r.duration_ms, r.started_at)
        for r in model.runs[-runs:]
    ]
    return ModelDetail(
        name=short_name(model.model_name),
        owner=model.owner,
        status=model_status(model),
        columns=len(model.columns),
        audits=tuple(audits),
        metrics=tuple(metrics),
        runs=tuple(reversed(recent)),
        schema_changes=tuple(
            (c.recorded_at, c.column_name, _change(c.change_type, c.old_type, c.new_type))
            for c in reversed(model.schema_changes[-5:])
        ),
        issues=tuple(open_issues([model])),
    )


def _change(kind: str, old: t.Optional[str], new: t.Optional[str]) -> str:
    if kind == "retyped":
        return f"retyped {old} → {new}"
    if kind == "added":
        return f"added ({new})" if new else "added"
    return kind


# --- JSON -----------------------------------------------------------------------------------------


def issue_json(issue: Issue) -> t.Dict[str, t.Any]:
    return {
        "model": short_name(issue.model_name),
        "signal": issue.signal,
        "status": issue.status,
        "first": issue.first,
        "last": issue.last,
        "intervals": issue.intervals,
        "rows": issue.rows,
        "detail": issue.detail,
    }


def run_json(run: t.Optional["InvocationRecord"]) -> t.Optional[t.Dict[str, t.Any]]:
    if run is None:
        return None
    return {
        "command": run.command,
        "status": run.status,
        "started_at": run.started_at,
        "finished_at": run.finished_at,
        "duration_ms": run.duration_ms,
        "model_runs": run.model_runs,
        "failed_runs": run.failed_runs,
    }


def health_json(item: Health) -> t.Dict[str, t.Any]:
    return {
        "environment": item.environment,
        "gateway": item.gateway,
        "schema": item.schema,
        "state_available": item.state_available,
        "models": item.counts,
        "last_run": run_json(item.last_run),
        "issues": [issue_json(i) for i in item.issues],
    }


def detail_json(item: ModelDetail) -> t.Dict[str, t.Any]:
    return {
        "model": item.name,
        "owner": item.owner,
        "status": item.status,
        "columns": item.columns,
        "audits": [a.__dict__ for a in item.audits],
        "metrics": [{**m.__dict__, "values": list(m.values)} for m in item.metrics],
        "runs": [
            {"interval": i, "status": s, "duration_ms": d, "started_at": at}
            for i, s, d, at in item.runs
        ],
        "schema_changes": [
            {"recorded_at": at, "column": c, "change": ch} for at, c, ch in item.schema_changes
        ],
        "issues": [issue_json(i) for i in item.issues],
    }
