"""Terminal output for ``sqlmesh-observe``, in the style of SQLMesh's own console.

Uses ``rich``, which SQLMesh already depends on. Colour and symbols on a terminal; plain text,
with a wide default width, when piped or in CI. ``NO_COLOR`` is respected by ``rich``.
"""

from __future__ import annotations

import os
import sys
import typing as t
from pathlib import Path

if t.TYPE_CHECKING:
    from rich.console import Console
    from rich.text import Text

    from sqlmesh_observability.alerts import Issue, MonitorOutcome
    from sqlmesh_observability.reader import InvocationRecord
    from sqlmesh_observability.summary import Health, ModelDetail

MARKS = {
    "fail": ("✗", "red"),
    "error": ("✗", "red"),
    "warn": ("⚠", "yellow"),
    "pass": ("✓", "green"),
    "skip": ("·", "dim"),
}
_SEVERITY_STATE = {0: "fail", 1: "warn", 2: "warn"}
_SPARK = "▁▂▃▄▅▆▇█"


def console(stderr: bool = False) -> "Console":
    from rich.console import Console

    stream = sys.stderr if stderr else sys.stdout
    terminal = hasattr(stream, "isatty") and stream.isatty()
    width = None if terminal else int(os.environ.get("COLUMNS") or 160)
    return Console(file=stream, highlight=False, width=width, soft_wrap=not terminal)


def _mark(state: t.Optional[str]) -> "Text":
    from rich.text import Text

    symbol, style = MARKS.get(state or "", ("·", "dim"))
    return Text(symbol, style=style)


def error(message: str, hint: t.Optional[str] = None) -> None:
    from rich.text import Text

    err = console(stderr=True)
    line = Text("Error: ", style="bold red")
    line.append(message)
    err.print(line)
    if hint:
        err.print(Text(hint, style="dim"))


def warning(message: str) -> None:
    from rich.text import Text

    console(stderr=True).print(Text(f"Warning: {message}", style="yellow"))


def source_line(environment: str, gateway: str, schema: str, extra: str = "") -> "Text":
    from rich.text import Text

    line = Text(environment, style="bold")
    line.append(f" · gateway {gateway} · schema {schema}", style="dim")
    if extra:
        line.append(f" · {extra}", style="dim")
    return line


def duration(ms: t.Optional[float]) -> str:
    if ms is None:
        return "-"
    seconds = ms / 1000
    if seconds < 60:
        return f"{seconds:.1f}s" if seconds < 10 else f"{seconds:.0f}s"
    minutes, rest = divmod(int(seconds), 60)
    return f"{minutes}m {rest}s" if minutes < 60 else f"{minutes // 60}h {minutes % 60}m"


def local_time(value: t.Optional[str]) -> str:
    """A UTC ``YYYY-MM-DD HH:MM:SS`` from the log, as local time to the minute."""
    import datetime

    if not value:
        return "-"
    try:
        at = datetime.datetime.strptime(value[:19], "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return value[:16]
    return at.replace(tzinfo=datetime.timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M")


def size(nbytes: int) -> str:
    if nbytes < 1024 * 1024:
        return f"{max(1, round(nbytes / 1024))} KB"
    return f"{nbytes / 1024 / 1024:.1f} MB"


def sparkline(values: t.Sequence[t.Optional[float]]) -> str:
    known = [v for v in values if v is not None]
    if not known:
        return ""
    lo, hi = min(known), max(known)
    span = hi - lo
    out = []
    for value in values:
        if value is None:
            out.append(" ")
        elif span == 0:
            out.append(_SPARK[3])
        else:
            out.append(_SPARK[round((value - lo) / span * (len(_SPARK) - 1))])
    return "".join(out)


# --- Health ---------------------------------------------------------------------------------------


def _counts(counts: t.Mapping[str, int]) -> "Text":
    from rich.text import Text

    line = Text()
    for state, label in (("fail", "failing"), ("warn", "warning"), ("pass", "passing")):
        symbol, style = MARKS[state]
        number = counts.get(state, 0)
        line.append(f"{symbol} {number} {label}", style=style if number else "dim")
        line.append("   ")
    return line


def _run_text(run: t.Optional["InvocationRecord"]) -> "Text":
    from rich.text import Text

    if run is None:
        return Text("no runs logged yet", style="dim")
    state = "pass" if run.status == "success" else "fail"
    line = _mark(state)
    when = local_time(run.finished_at or run.started_at)
    line.append(f" {run.command or 'run'} {run.status or ''} · {when}")
    detail = f" · {run.model_runs} batches"
    if run.failed_runs:
        detail += f", {run.failed_runs} failed"
    line.append(detail + f" · {duration(run.duration_ms)}", style="dim")
    return line


_SHORT_STATUS = {
    "blocking failure": "blocking",
    "non-blocking failure": "non-blocking",
    "audit error": "error",
    "run error": "error",
}


def _when(issue: "Issue") -> str:
    """``2024-01-01 → 01-15 (15)``: the range, shortened where the year (and month) repeat."""
    first, last = issue.first or "-", issue.last or "-"
    if issue.intervals == 1 or first == last:
        return first
    if first[:7] == last[:7]:
        tail = last[8:]
    elif first[:4] == last[:4]:
        tail = last[5:]
    else:
        tail = last
    return f"{first} → {tail} ({issue.intervals})"


def _issue_table(issues: t.Sequence["Issue"], limit: t.Optional[int] = None) -> t.Any:
    from rich.table import Table
    from rich.text import Text

    from sqlmesh_observability.textfmt import short_name

    table = Table(box=None, show_header=True, header_style="dim", pad_edge=False)
    table.add_column("")
    table.add_column("Model", no_wrap=True)
    table.add_column("Issue", overflow="fold", ratio=1)
    table.add_column("Intervals", no_wrap=True)
    table.add_column("Kind", no_wrap=True)
    table.add_column("Detail", overflow="fold")
    shown = issues if limit is None else issues[:limit]
    for issue in shown:
        table.add_row(
            _mark(_SEVERITY_STATE.get(issue.severity, "warn")),
            Text(short_name(issue.model_name), style="bold"),
            Text(issue.signal),
            Text(_when(issue)),
            Text(_SHORT_STATUS.get(issue.status, issue.status), style="dim"),
            Text(issue.summary, style="dim"),
        )
    return table


def show_health(item: "Health", limit: t.Optional[int] = None, elapsed: str = "") -> None:
    from rich.text import Text

    out = console()
    models = sum(item.counts.values())
    extra = f"{models} models" + (f" · read in {elapsed}" if elapsed else "")
    out.print(source_line(item.environment, item.gateway, item.schema, extra))
    if not item.state_available:
        out.print(
            Text(
                "SQLMesh state could not be read: showing only the latest run in this environment",
                style="yellow",
            )
        )
    out.print()
    line = Text("Models     ", style="dim")
    line.append_text(_counts(item.counts))
    out.print(line)
    run = Text("Last run   ", style="dim")
    run.append_text(_run_text(item.last_run))
    out.print(run)
    out.print()
    if not item.issues:
        out.print(Text("✓ No open issues", style="green"))
        return
    title = Text("Open issues", style="bold")
    title.append(f"  {len(item.issues)}", style="dim")
    out.print(title)
    out.print(_issue_table(item.issues, limit))
    hidden = len(item.issues) - (limit or len(item.issues))
    if hidden > 0:
        out.print(Text(f"… and {hidden} more: sqlmesh-observe status", style="dim"))


def show_model(item: "ModelDetail") -> None:
    from rich.table import Table
    from rich.text import Text

    out = console()
    head = _mark(item.status)
    head.append(f" {item.name}", style="bold")
    head.append(f"  owner {item.owner or '-'} · {item.columns} columns", style="dim")
    out.print(head)

    if item.issues:
        out.print()
        out.print(Text("Open issues", style="bold"))
        out.print(_issue_table(item.issues))

    out.print()
    out.print(Text("Audits", style="bold"))
    if not item.audits:
        out.print(Text("  none logged", style="dim"))
    else:
        table = Table(box=None, header_style="dim", pad_edge=False)
        for name in ("", "Audit", "Kind", "Last interval", "Rows", "Failing intervals"):
            table.add_column(name, overflow="fold")
        for audit in item.audits:
            kind = "blocking" if audit.blocking else "non-blocking"
            table.add_row(
                _mark(audit.status),
                audit.audit,
                Text(kind, style="dim"),
                audit.last_interval or "-",
                "-" if audit.rows is None else f"{audit.rows:,}",
                str(audit.failing_intervals) if audit.failing_intervals else "",
            )
        out.print(table)

    if item.metrics:
        from sqlmesh_observability.textfmt import number

        out.print()
        out.print(Text("Monitors", style="bold"))
        table = Table(box=None, header_style="dim", pad_edge=False)
        for name in ("", "Metric", "Latest", "Expected", "Interval", "Trend"):
            table.add_column(name, no_wrap=True)
        for metric in item.metrics:
            table.add_row(
                _mark("warn" if metric.anomaly else "pass"),
                metric.metric,
                number(metric.latest),
                Text(metric.expected, style="dim"),
                metric.interval or "-",
                Text(sparkline(metric.values), style="cyan"),
            )
        out.print(table)

    if item.schema_changes:
        out.print()
        out.print(Text("Schema changes", style="bold"))
        for recorded, column, change in item.schema_changes:
            line = Text("  ↻ ", style="cyan")
            line.append(f"{column} {change}")
            line.append(f"  {local_time(recorded)}", style="dim")
            out.print(line)

    out.print()
    out.print(Text("Recent runs", style="bold"))
    if not item.runs:
        out.print(Text("  none logged", style="dim"))
        return
    table = Table(box=None, header_style="dim", pad_edge=False)
    for name in ("", "Interval", "Status", "Duration", "Run started"):
        table.add_column(name, no_wrap=True)
    for interval, status, ms, started in item.runs:
        state = "pass" if status == "success" else ("skip" if status is None else "fail")
        table.add_row(
            _mark(state), interval or "-", status or "-", duration(ms), local_time(started)
        )
    out.print(table)


def show_report_written(path: Path, item: "Health", elapsed: str) -> None:
    from rich.text import Text

    show_health(item, limit=5, elapsed=elapsed)
    out = console()
    out.print()
    line = Text("✓ ", style="green")
    line.append(f"Wrote {path}", style="bold")
    line.append(f" ({size(path.stat().st_size)})", style="dim")
    out.print(line)
    out.print(Text(f"  {path.resolve().as_uri()}", style="dim"))


# --- monitor --------------------------------------------------------------------------------------


def show_monitor(outcome: "MonitorOutcome") -> None:
    from rich.text import Text

    out = console()
    out.print(source_line(outcome.environment, outcome.gateway, outcome.schema))
    out.print()
    if not outcome.groups:
        out.print(Text(f"✓ No new issues in {outcome.environment}", style="green"))
        return
    sending = outcome.target is not None and not outcome.dry_run
    for item in outcome.groups:
        head = _mark("fail" if item.failing else "warn")
        head.append(f" {item.headline(outcome.environment)}", style="bold")
        out.print(head)
        out.print(_issue_table(item.issues))
        out.print()
    if outcome.dry_run:
        out.print(Text("Dry run: nothing sent and the watermark was not moved.", style="yellow"))
        return
    if not sending:
        out.print(
            Text(
                "No alert_target in install(), so nothing was sent. These issues are now marked "
                "as seen.",
                style="dim",
            )
        )
        return
    for delivery in outcome.deliveries:
        whom = delivery.owner or "models with no owner"
        noun = "issue" if delivery.issues == 1 else "issues"
        if delivery.error is None:
            line = Text("✓ ", style="green")
            line.append(f"Sent {delivery.issues} {noun} for {whom}")
            line.append(f" via {outcome.target}", style="dim")
            out.print(line)
    if outcome.failed:
        failed = outcome.deliveries[-1]
        error(
            f"sending the alert for {failed.owner or 'models with no owner'} failed: "
            f"{failed.error}",
            "The watermark was not moved, so the next monitor run sends these issues again.",
        )


# --- init-audits ----------------------------------------------------------------------------------


def show_audit_files(states: t.Mapping[str, str], force: bool) -> None:
    from rich.table import Table
    from rich.text import Text

    styles = {"written": "green", "unchanged": "dim", "differs": "yellow", "overwritten": "yellow"}
    table = Table(box=None, show_header=False, pad_edge=False)
    table.add_column("")
    table.add_column("")
    for path, state in states.items():
        table.add_row(Text(state, style=styles.get(state, "")), path)
    console().print(table)
