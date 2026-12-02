"""``sqlmesh-observe`` command line entry point.

Commands: ``init-audits``, ``report``, ``status``, ``monitor``, and ``serve``. Output goes through
:mod:`sqlmesh_observability.terminal`; ``--json`` prints plain data instead.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import typing as t

MISSING_LOG_HINT = (
    "Run a plan or run with install() in config.py first, or point --gateway and --schema at "
    "the log."
)


def _elapsed(start: float) -> str:
    return f"{time.monotonic() - start:.1f}s"


def _print_json(data: t.Any) -> None:
    print(json.dumps(data, indent=2, default=str))


def _load(args: argparse.Namespace) -> t.Any:
    """Report data for the command's options, or None after printing why it could not load."""
    from sqlmesh_observability import terminal
    from sqlmesh_observability.reader import MissingAuditTableError, load_report_data

    try:
        data = load_report_data(
            path=args.path, gateway=args.gateway, schema=args.schema, environment=args.environment
        )
    except MissingAuditTableError as error:
        terminal.error(f"no observability log in schema '{error.schema}'.", MISSING_LOG_HINT)
        return None
    if not data.state_available and not getattr(args, "json", False):
        terminal.warning(
            f"SQLMesh state for environment '{data.environment}' could not be read; showing only "
            "the latest invocation that targeted it."
        )
    return data


def _init_audits(args: argparse.Namespace) -> int:
    from sqlmesh_observability import terminal
    from sqlmesh_observability.audits import audit_file_states, copy_audits

    before = audit_file_states(args.path)
    differs = [path for path, state in before.items() if state == "differs"]
    if differs and not args.force:
        terminal.show_audit_files(before, force=False)
        terminal.error(
            f"{len(differs)} {'file differs' if len(differs) == 1 else 'files differ'} from the "
            "shipped audits, so nothing was written.",
            "Run again with --force to overwrite them, after saving any local edits.",
        )
        return 1
    copy_audits(args.path, force=args.force)
    shown = {
        path: {"new": "written", "differs": "overwritten"}.get(state, state)
        for path, state in before.items()
    }
    terminal.show_audit_files(shown, force=args.force)
    return 0


def _report(args: argparse.Namespace) -> int:
    from pathlib import Path

    from sqlmesh_observability import terminal
    from sqlmesh_observability.report import write_report
    from sqlmesh_observability.summary import health

    start = time.monotonic()
    data = _load(args)
    if data is None:
        return 1
    written = Path(write_report(data, args.output, history=args.history))
    terminal.show_report_written(written, health(data), _elapsed(start))
    if args.open:
        import webbrowser

        webbrowser.open(written.resolve().as_uri())
    return 0


def _status(args: argparse.Namespace) -> int:
    from sqlmesh_observability import terminal
    from sqlmesh_observability.summary import (
        ModelNotFound,
        detail,
        detail_json,
        find_model,
        health,
        health_json,
    )

    start = time.monotonic()
    data = _load(args)
    if data is None:
        return 1
    if args.model:
        try:
            model = find_model(data, args.model)
        except ModelNotFound as missing:
            names = ", ".join(missing.suggestions) or "none logged"
            terminal.error(f"no model matches '{missing.wanted}'.", f"Models: {names}")
            return 2
        item = detail(model)
        if args.json:
            _print_json(detail_json(item))
        else:
            terminal.show_model(item)
        return item.exit_code(args.fail_on)
    summary = health(data)
    if args.json:
        _print_json(health_json(summary))
    else:
        terminal.show_health(summary, elapsed=_elapsed(start))
    return summary.exit_code(args.fail_on)


def _serve(args: argparse.Namespace) -> int:
    from rich.text import Text

    from sqlmesh_observability import terminal
    from sqlmesh_observability.app import SERVE_EXTRA_HINT, create_app

    try:
        import uvicorn

        app = create_app(
            path=args.path,
            gateway=args.gateway,
            schema=args.schema,
            environment=args.environment,
            history=args.history,
        )
    except ImportError:
        terminal.error(SERVE_EXTRA_HINT)
        return 1
    out = terminal.console()
    line = Text("Serving ", style="bold")
    line.append(args.environment, style="bold")
    line.append(f" at http://{args.host}:{args.port}", style="bold cyan")
    out.print(line)
    out.print(Text("Each page load reads the log again. Press Ctrl+C to stop.", style="dim"))
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
    return 0


def _monitor(args: argparse.Namespace) -> int:
    from dataclasses import asdict

    from sqlmesh_observability import terminal
    from sqlmesh_observability.alerts import monitor
    from sqlmesh_observability.reader import MissingAuditTableError
    from sqlmesh_observability.summary import issue_json

    try:
        outcome = monitor(
            path=args.path,
            gateway=args.gateway,
            schema=args.schema,
            environment=args.environment,
            dry_run=args.dry_run,
        )
    except MissingAuditTableError as error:
        terminal.error(f"no observability log in schema '{error.schema}'.", MISSING_LOG_HINT)
        return 1
    if args.json:
        _print_json(
            {
                "environment": outcome.environment,
                "dry_run": outcome.dry_run,
                "sent": bool(outcome.deliveries) and not outcome.failed,
                "target": outcome.target,
                "watermark_moved": outcome.watermark_moved,
                "groups": [
                    {
                        "owner": item.owner,
                        "failing": item.failing,
                        "issues": [issue_json(i) for i in item.issues],
                    }
                    for item in outcome.groups
                ],
                "deliveries": [asdict(d) for d in outcome.deliveries],
            }
        )
    else:
        terminal.show_monitor(outcome)
    return outcome.exit_code(args.fail_on)


# --- Arguments ------------------------------------------------------------------------------------


def _add_source_options(command: argparse.ArgumentParser) -> None:
    """The options every read-side command shares: where the log is and which environment."""
    command.add_argument(
        "--path", default=".", help="Directory containing config.py (model files are not required)."
    )
    command.add_argument(
        "--gateway",
        default=None,
        help="Gateway holding observability tables (defaults to install() or default_gateway).",
    )
    command.add_argument(
        "--schema",
        default=None,
        help="Observability schema (defaults to install() schema or 'observability').",
    )
    command.add_argument(
        "--environment",
        default="prod",
        help="Target environment to scope to (default: prod).",
    )


def _add_history_option(command: argparse.ArgumentParser) -> None:
    from sqlmesh_observability.payload import DEFAULT_HISTORY

    command.add_argument(
        "--history",
        type=int,
        default=DEFAULT_HISTORY,
        help=f"Intervals of history to keep per model and metric (default: {DEFAULT_HISTORY}).",
    )


def _add_fail_on(command: argparse.ArgumentParser, default: str, what: str) -> None:
    command.add_argument(
        "--fail-on",
        choices=("blocking", "any", "never"),
        default=default,
        help=f"Exit 1 when {what} include a blocking failure, any issue, or never "
        f"(default: {default}).",
    )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sqlmesh-observe", description="Observability for SQLMesh projects."
    )
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    init_audits = commands.add_parser(
        "init-audits", help="Copy the package audits into the project's audits/ directory."
    )
    init_audits.add_argument("--path", default=".", help="SQLMesh project directory.")
    init_audits.add_argument(
        "--force", action="store_true", help="Overwrite audit files that differ."
    )
    init_audits.set_defaults(handler=_init_audits)

    report = commands.add_parser(
        "report", help="Generate a self-contained static HTML observability report."
    )
    _add_source_options(report)
    _add_history_option(report)
    report.add_argument(
        "-o",
        "--output",
        default="report.html",
        help="Output HTML file path (default: report.html).",
    )
    report.add_argument("--open", action="store_true", help="Open the report in a browser.")
    report.set_defaults(handler=_report)

    status = commands.add_parser(
        "status",
        help="Show model health and open issues, or one model's audits, runs, and metrics.",
    )
    status.add_argument(
        "model", nargs="?", help="A model name: full, without catalog, or the table name alone."
    )
    _add_source_options(status)
    _add_fail_on(status, "blocking", "open issues")
    status.add_argument("--json", action="store_true", help="Print JSON instead of a summary.")
    status.set_defaults(handler=_status)

    monitor = commands.add_parser(
        "monitor",
        help="Send one grouped message per owner for new prod audit failures and anomalies.",
    )
    _add_source_options(monitor)
    monitor.add_argument(
        "--dry-run",
        action="store_true",
        help="Show what would be sent without sending it or moving the watermark.",
    )
    _add_fail_on(monitor, "never", "new issues")
    monitor.add_argument("--json", action="store_true", help="Print JSON instead of a summary.")
    monitor.set_defaults(handler=_monitor)

    serve = commands.add_parser(
        "serve", help="Serve the report as a read-only web app (needs the [serve] extra)."
    )
    _add_source_options(serve)
    _add_history_option(serve)
    serve.add_argument("--host", default="127.0.0.1", help="Bind address (default: 127.0.0.1).")
    serve.add_argument("--port", type=int, default=8000, help="Port (default: 8000).")
    serve.set_defaults(handler=_serve)
    return parser


def main(argv: t.Optional[t.Sequence[str]] = None) -> int:
    args = _parser().parse_args(argv)
    return int(args.handler(args))


def entrypoint() -> None:
    sys.exit(main())
