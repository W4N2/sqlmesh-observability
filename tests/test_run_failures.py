"""Tests: models that fail without a failing audit, from the log to alerts, status, and report."""

from __future__ import annotations

import json
import typing as t
from pathlib import Path

import pytest
from conftest import RUN_EXECUTION_TIME, Probe
from test_report import (
    FIVE_NULL_ROWS,
    ONE_ROW,
    _install_on_load,
    _plan,
    _write_model,
)

if t.TYPE_CHECKING:
    from sqlmesh_observability.alerts import Alert
    from sqlmesh_observability.collector import Collector
    from sqlmesh_observability.reader import ModelReport, ReportData

AUDIT = "not_null(columns := (id))"
MISSING_SOURCE = "SELECT CAST(@start_ds AS DATE) AS ds, id FROM missing_schema.missing_table"
# Passes when SQLMesh creates the table (no rows are read) and fails when it evaluates an interval.
BAD_CAST = "SELECT CAST(@start_ds AS DATE) AS ds, CAST(v AS INT) AS id FROM (SELECT 'x' AS v)"


@pytest.fixture
def collector() -> t.Iterator["Collector"]:
    from sqlmesh_observability import collector as collector_module

    collector_module._reset_for_tests()
    yield collector_module.get_collector()
    collector_module._reset_for_tests()


def _report(project: Path) -> "ReportData":
    from sqlmesh_observability.reader import load_report_data

    return load_report_data(project)


def _model(data: "ReportData", name: str = "obs.events") -> "ModelReport":
    from sqlmesh_observability.summary import find_model

    return find_model(data, name)


def _run_alerts(data: "ReportData") -> t.List["Alert"]:
    from sqlmesh_observability.alerts import candidates

    return [a for a in candidates(data) if a.kind == "run"]


def _failed_plan(project: Path, select: str, audits: str = AUDIT) -> None:
    from sqlmesh.core.context import Context
    from sqlmesh.utils.errors import PlanError

    _write_model(project, "events.sql", "obs.events", select, audits, owner="ops")
    context = Context(paths=str(project))
    with pytest.raises(PlanError):
        _plan(context)
    context.close()


@pytest.mark.parametrize(
    "select, signal, error",
    [
        (MISSING_SOURCE, "table setup", "missing_table"),
        (BAD_CAST, "model run", "Could not convert"),
    ],
)
def test_failed_model_is_failing_and_alerts_once(
    project: Path, probe: Probe, collector: "Collector", select: str, signal: str, error: str
) -> None:
    from sqlmesh.core.notification_target import GenericNotificationTarget, NotificationStatus

    from sqlmesh_observability.alerts import monitor
    from sqlmesh_observability.payload import build_payload, model_status
    from sqlmesh_observability.report import render_report
    from sqlmesh_observability.summary import health, open_issues

    sent: t.List[t.Any] = []

    class Recorder(GenericNotificationTarget):
        def send(self, notification_status: t.Any, msg: str, **kwargs: t.Any) -> None:
            sent.append((notification_status, msg, kwargs))

    _install_on_load(probe, alert_target=Recorder())
    _failed_plan(project, select)

    data = _report(project)
    model = _model(data)
    assert model_status(model) == "fail"
    assert data.failing_model_count == 1
    assert health(data).exit_code("blocking") == 1
    (issue,) = open_issues([model])
    assert (issue.signal, issue.status, issue.severity) == (signal, "run error", 0)
    assert error in issue.detail

    payload = build_payload(data)
    assert payload["summary"]["models"]["fail"] == 1
    assert {(i["kind"], i["signal"]) for i in payload["issues"]} == {("run", signal)}
    assert error in payload["issues"][0]["error"]
    fallback = render_report(data).split('<script type="application/json"')[0]
    assert signal in fallback and error in fallback

    monitor(project)
    ((status, message, kwargs),) = sent
    assert status == NotificationStatus.FAILURE
    assert kwargs["owner"] == "ops"
    assert {a["kind"] for a in kwargs["alerts"]} == {"run"}
    assert f"{signal} · " in message and error in message
    assert len(message.splitlines()) == 2, "a long error stays on its issue's line"
    monitor(project)
    assert len(sent) == 1


@pytest.mark.usefixtures("collector")
def test_blocking_audit_failure_is_not_reported_twice(project: Path, probe: Probe) -> None:
    from sqlmesh_observability.summary import open_issues

    _install_on_load(probe)
    _failed_plan(project, FIVE_NULL_ROWS)

    data = _report(project)
    assert any(r.status == "failure" for r in _model(data).runs)
    assert _run_alerts(data) == []
    assert {i.status for i in open_issues(data.models)} == {"blocking failure"}


@pytest.mark.usefixtures("collector")
def test_failure_closes_when_the_model_next_succeeds(project: Path, probe: Probe) -> None:
    from sqlmesh.core.context import Context

    from sqlmesh_observability.payload import model_status

    _install_on_load(probe)
    flag = "SELECT CAST(@start_ds AS DATE) AS ds, CAST(v AS INT) AS id FROM raw.src"
    _write_model(project, "events.sql", "obs.events", flag, AUDIT)
    context = Context(paths=str(project))
    context.engine_adapter.execute("CREATE SCHEMA raw")
    context.engine_adapter.execute("CREATE TABLE raw.src AS SELECT '1' AS v")
    _plan(context)

    context.engine_adapter.execute("UPDATE raw.src SET v = 'x'")
    context.run(execution_time="2024-01-04")
    assert model_status(_model(_report(project))) == "fail"

    context.engine_adapter.execute("UPDATE raw.src SET v = '1'")
    context.run(execution_time=RUN_EXECUTION_TIME)
    data = _report(project)
    assert model_status(_model(data)) == "pass"
    assert len(_run_alerts(data)) == 1, "monitor can still report it if it has not run since"
    context.close()


def test_failed_schema_migration_names_the_model_until_a_plan_succeeds(
    project: Path, probe: Probe, collector: "Collector", monkeypatch: pytest.MonkeyPatch
) -> None:
    """A migration that succeeds on the next plan runs no model, so the plan closes the failure."""
    from sqlmesh.core.context import Context
    from sqlmesh.core.engine_adapter.duckdb import DuckDBEngineAdapter
    from sqlmesh.utils.errors import MigrationNotSupportedError

    from sqlmesh_observability.payload import model_status

    _install_on_load(probe)
    _write_model(project, "events.sql", "obs.events", ONE_ROW, AUDIT)
    context = Context(paths=str(project))
    _plan(context)
    _write_model(project, "events.sql", "obs.events", ONE_ROW + ", 2 AS extra", AUDIT)
    context.load()

    def refuse(*args: t.Any, **kwargs: t.Any) -> None:
        raise MigrationNotSupportedError("cannot alter this table")  # SQLMesh does not retry it

    with monkeypatch.context() as patched:
        patched.setattr(DuckDBEngineAdapter, "alter_table", refuse)
        with pytest.raises(Exception):
            _plan(context, forward_only=True)

    assert collector.finished[-1].status == "failure"
    (failed,) = [m for m in collector.finished[-1].models if m.status == "failure"]
    assert failed.model_name == '"warehouse"."obs"."events"'
    assert failed.physical_table == context.table_name("obs.events", prod=True)
    assert (failed.interval_start, failed.error_message) == (None, "cannot alter this table")
    data = _report(project)
    assert model_status(_model(data)) == "fail"
    assert [a.signal for a in _run_alerts(data)] == ["table setup"]

    _plan(context, forward_only=True)
    assert collector.finished[-1].status == "success"
    assert model_status(_model(_report(project))) == "pass"
    context.close()


def test_circuit_breaker_is_not_a_failed_model(
    project: Path, probe: Probe, collector: "Collector"
) -> None:
    """SQLMesh restarts the run when the environment changes under it; no model failed."""
    from sqlmesh.core.context import Context
    from sqlmesh.utils.errors import CircuitBreakerError

    _install_on_load(probe)
    _write_model(project, "events.sql", "obs.events", ONE_ROW, AUDIT)
    context = Context(paths=str(project))
    _plan(context)
    with pytest.raises(CircuitBreakerError):
        context.scheduler(environment="prod").run(
            "prod", execution_time=RUN_EXECUTION_TIME, circuit_breaker=lambda: True
        )
    collector.arm("plan", "prod", None)  # hands off the invocation the scheduler opened
    assert collector.finished[-1].models == []
    context.close()


def test_slack_shows_the_run_error() -> None:
    from sqlmesh_observability.alerts import Alert, issues
    from sqlmesh_observability.slack import _issue_attachment

    alert = Alert(
        kind="run",
        severity=0,
        model_name='"db"."shop"."orders"',
        owner=None,
        signal="table setup",
        interval_start=None,
        status="run error",
        detail="Catalog Error: no such table\nDid you mean orders?",
        invocation_id="i1",
    )
    attachment = _issue_attachment(issues([alert])[0])
    assert attachment["color"] == "#E01E5A"
    title, error = attachment["blocks"]
    assert title["text"]["text"] == "*table setup failed on db.shop.orders*"
    assert "Did you mean orders?" in error["text"]["text"]
    assert "Catalog Error" not in json.dumps(title), "the error is shown once"
