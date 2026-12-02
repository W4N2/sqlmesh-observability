"""Tests: what ``sqlmesh-observe`` prints, its exit codes, and the plan/run summary."""

from __future__ import annotations

import json
import typing as t
from pathlib import Path

import pytest
from conftest import Probe
from test_alerts import SENT, _owned_failures, _target, _watermarks
from test_report import (  # noqa: F401  (collector is a fixture)
    FIVE_NULL_ROWS,
    ONE_ROW,
    _install_on_load,
    _plan,
    _write_model,
    collector,
)


def _cli(*args: str) -> int:
    from sqlmesh_observability.cli import main

    return main(list(args))


def _failing_and_warning(project: Path, probe: Probe, **install: t.Any) -> None:
    """Prod has obs.events (passing) and obs.refunds (non-blocking failure); obs.broken fails its
    blocking audit on both intervals and is never promoted."""
    from sqlmesh.core.context import Context
    from sqlmesh.utils.errors import PlanError

    _install_on_load(probe, **install)
    _write_model(project, "events.sql", "obs.events", ONE_ROW, "not_null(columns := (id))")
    _write_model(
        project,
        "refunds.sql",
        "obs.refunds",
        "SELECT CAST(@start_ds AS DATE) AS ds, 999 AS id",
        "accepted_values_non_blocking(column := id, is_in := (1, 2))",
        owner="payments-team",
    )
    context = Context(paths=str(project))
    _plan(context)
    _write_model(
        project,
        "broken.sql",
        "obs.broken",
        FIVE_NULL_ROWS,
        "not_null(columns := (id))",
        owner="payments-team",
    )
    context.load()
    with pytest.raises(PlanError):
        _plan(context)
    context.close()


# --- report ---------------------------------------------------------------------------------------


@pytest.mark.usefixtures("collector")
def test_report_prints_where_it_read_health_and_the_file(
    project: Path, probe: Probe, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _failing_and_warning(project, probe)
    out_file = tmp_path / "out.html"
    assert _cli("report", "--path", str(project), "-o", str(out_file)) == 0
    out = capsys.readouterr().out
    assert "prod" in out and "gateway local" in out and "schema observability" in out
    assert "1 failing" in out and "1 warning" in out and "1 passing" in out
    assert str(out_file) in out and "KB" in out
    assert out_file.exists()


@pytest.mark.usefixtures("collector")
def test_report_missing_schema_says_what_to_do(
    project: Path, probe: Probe, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _install_on_load(probe)
    rc = _cli("report", "--path", str(project), "--schema", "nope", "-o", str(tmp_path / "x.html"))
    err = capsys.readouterr().err
    assert rc == 1
    assert "nope" in err and "--schema" in err


# --- status ---------------------------------------------------------------------------------------


@pytest.mark.usefixtures("collector")
def test_status_lists_open_issues_and_fails_on_blocking(
    project: Path, probe: Probe, capsys: pytest.CaptureFixture[str]
) -> None:
    _failing_and_warning(project, probe)
    assert _cli("status", "--path", str(project)) == 1
    out = capsys.readouterr().out
    assert "1 failing" in out and "1 warning" in out
    assert "obs.broken" in out and "not_null" in out
    assert "2024-01-01 → 02 (2)" in out and "10 rows" in out
    assert "obs.refunds" in out and "accepted_values_non_blocking" in out
    assert "obs.events" not in out.split("Open issues")[-1]

    assert _cli("status", "--path", str(project), "--fail-on", "never") == 0
    assert _cli("status", "--path", str(project), "--fail-on", "any") == 1


@pytest.mark.usefixtures("collector")
def test_status_passes_when_only_warnings(
    project: Path, probe: Probe, capsys: pytest.CaptureFixture[str]
) -> None:
    _owned_failures(project, probe)
    assert _cli("status", "--path", str(project)) == 0
    assert _cli("status", "--path", str(project), "--fail-on", "any") == 1


@pytest.mark.usefixtures("collector")
def test_status_json(project: Path, probe: Probe, capsys: pytest.CaptureFixture[str]) -> None:
    _failing_and_warning(project, probe)
    capsys.readouterr()
    assert _cli("status", "--path", str(project), "--json") == 1
    data = json.loads(capsys.readouterr().out)
    assert data["environment"] == "prod"
    assert data["models"] == {"fail": 1, "warn": 1, "pass": 1}
    (blocking,) = [i for i in data["issues"] if i["status"] == "blocking failure"]
    assert blocking["model"].endswith("obs.broken")
    assert blocking["first"] == "2024-01-01" and blocking["last"] == "2024-01-02"
    assert blocking["intervals"] == 2 and blocking["rows"] == 10
    assert data["last_run"]["command"] == "plan"


@pytest.mark.usefixtures("collector")
def test_status_for_one_model(
    project: Path, probe: Probe, capsys: pytest.CaptureFixture[str]
) -> None:
    _failing_and_warning(project, probe)
    capsys.readouterr()
    assert _cli("status", "--path", str(project), "broken") == 1
    out = capsys.readouterr().out
    assert "obs.broken" in out and "payments-team" in out
    assert "not_null" in out and "fail" in out
    assert "2024-01-02" in out  # its runs

    assert _cli("status", "--path", str(project), "obs.events") == 0
    assert "not_null" in capsys.readouterr().out


@pytest.mark.usefixtures("collector")
def test_status_unknown_model_suggests_names(
    project: Path, probe: Probe, capsys: pytest.CaptureFixture[str]
) -> None:
    _failing_and_warning(project, probe)
    capsys.readouterr()
    assert _cli("status", "--path", str(project), "event") == 2
    err = capsys.readouterr().err
    assert "event" in err and "obs.events" in err


# --- monitor --------------------------------------------------------------------------------------


@pytest.mark.usefixtures("collector")
def test_monitor_dry_run_sends_nothing_and_keeps_the_watermark(
    project: Path, probe: Probe, capsys: pytest.CaptureFixture[str]
) -> None:
    _owned_failures(project, probe, alert_target=_target())
    assert _cli("monitor", "--path", str(project), "--dry-run") == 0
    out = capsys.readouterr().out
    assert SENT == [] and _watermarks(project) == []
    assert "payments-team" in out and "growth-team" in out
    assert "dry run" in out.lower()


@pytest.mark.usefixtures("collector")
def test_monitor_reports_each_send(
    project: Path, probe: Probe, capsys: pytest.CaptureFixture[str]
) -> None:
    _owned_failures(project, probe, alert_target=_target())
    assert _cli("monitor", "--path", str(project)) == 0
    out = capsys.readouterr().out
    assert "sent" in out.lower() and "payments-team" in out and "growth-team" in out

    assert _cli("monitor", "--path", str(project)) == 0
    assert "no new issues" in capsys.readouterr().out.lower()


@pytest.mark.usefixtures("collector")
def test_monitor_fail_on(project: Path, probe: Probe) -> None:
    _owned_failures(project, probe)
    assert _cli("monitor", "--path", str(project), "--dry-run", "--fail-on", "blocking") == 0
    assert _cli("monitor", "--path", str(project), "--dry-run", "--fail-on", "any") == 1


@pytest.mark.usefixtures("collector")
def test_monitor_json(project: Path, probe: Probe, capsys: pytest.CaptureFixture[str]) -> None:
    _owned_failures(project, probe)
    capsys.readouterr()
    assert _cli("monitor", "--path", str(project), "--json") == 0
    data = json.loads(capsys.readouterr().out)
    assert data["environment"] == "prod" and data["sent"] is False
    assert {g["owner"] for g in data["groups"]} == {"payments-team", "growth-team"}
    assert all(g["issues"] for g in data["groups"])
    assert data["watermark_moved"] is True


# --- init-audits ----------------------------------------------------------------------------------


def test_init_audits_shows_each_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert _cli("init-audits", "--path", str(tmp_path)) == 0
    out = capsys.readouterr().out
    assert "audits/volume_anomaly.sql" in out and "written" in out

    assert _cli("init-audits", "--path", str(tmp_path)) == 0
    out = capsys.readouterr().out
    assert "unchanged" in out and "written" not in out

    (tmp_path / "audits" / "volume_anomaly.sql").write_text("-- edited\n")
    assert _cli("init-audits", "--path", str(tmp_path)) == 1
    captured = capsys.readouterr()
    assert "differs" in captured.out and "--force" in captured.err
    assert (tmp_path / "audits" / "volume_anomaly.sql").read_text() == "-- edited\n"


# --- plan/run summary -----------------------------------------------------------------------------


def _record_status(monkeypatch: pytest.MonkeyPatch) -> t.List[str]:
    from sqlmesh.core.console import get_console

    printed: t.List[str] = []
    monkeypatch.setattr(get_console(), "log_status_update", printed.append)
    return printed


def _volume_spike(project: Path, **install: t.Any) -> None:
    from sqlmesh.core.context import Context

    _write_model(
        project,
        "events.sql",
        "obs.events",
        "SELECT CAST(@start_ds AS DATE) AS ds, id FROM raw.src",
        "not_null(columns := (id))",
        owner="ops",
    )
    context = Context(paths=str(project))
    context.engine_adapter.execute("CREATE SCHEMA IF NOT EXISTS raw")
    context.engine_adapter.execute("CREATE TABLE raw.src AS SELECT range AS id FROM range(10)")
    context.load()
    _plan(context, execution_time="2024-01-09")
    context.engine_adapter.execute("INSERT INTO raw.src SELECT range FROM range(10, 500)")
    context.run(execution_time="2024-01-10")
    context.close()


@pytest.mark.usefixtures("collector")
def test_run_summary_shows_new_anomalies(
    project: Path, probe: Probe, monkeypatch: pytest.MonkeyPatch
) -> None:
    printed = _record_status(monkeypatch)
    _install_on_load(probe, monitors={"volume": True})
    _volume_spike(project)
    ours = [p for p in printed if "sqlmesh-observability" in p]
    assert len(ours) == 1, "only the run with the spike has news"
    (summary,) = ours
    assert "1 anomaly" in summary
    assert "obs.events" in summary and "row_count" in summary and "500" in summary
    assert "2024-01-09" in summary and "sqlmesh-observe status" in summary


@pytest.mark.usefixtures("collector")
def test_run_summary_shows_schema_changes(
    project: Path, probe: Probe, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sqlmesh.core.context import Context

    printed = _record_status(monkeypatch)
    _install_on_load(probe, monitors={"schema": True})
    _write_model(project, "events.sql", "obs.events", ONE_ROW, "not_null(columns := (id))")
    context = Context(paths=str(project))
    _plan(context)
    assert not [p for p in printed if "sqlmesh-observability" in p]

    _write_model(
        project, "events.sql", "obs.events", ONE_ROW + ", 2 AS extra", "not_null(columns := (id))"
    )
    context.load()
    _plan(context, forward_only=True)
    context.close()
    (summary,) = [p for p in printed if "sqlmesh-observability" in p]
    assert "1 schema change" in summary and "extra" in summary and "added" in summary


@pytest.mark.usefixtures("collector")
def test_run_summary_can_be_turned_off(
    project: Path, probe: Probe, monkeypatch: pytest.MonkeyPatch
) -> None:
    printed = _record_status(monkeypatch)
    _install_on_load(probe, monitors={"volume": True}, console_summary=False)
    _volume_spike(project)
    assert not [p for p in printed if "sqlmesh-observability" in p]


def test_write_warning_does_not_double_punctuation() -> None:
    from sqlmesh_observability.writer import _sentence

    assert _sentence("Catalog missing does not exist!") == "Catalog missing does not exist!"
    assert _sentence("table not found") == "table not found."
