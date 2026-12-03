"""Replay real public data through a SQLMesh project one day at a time, and count what is flagged.

Synthetic tests show that the audits and monitors catch a planted problem. This shows how often
they fire on real data with weekly cycles, holidays, growth, and one real outage, which is what
decides whether people keep them on.

    MOTHERDUCK_TOKEN=... python scripts/replay.py /tmp/replay

The data comes from MotherDuck's public ``sample_data`` share (a free account's token is enough):

    raw.service_requests  NYC 311 requests, 2022-01-01 to 2023-03-11 (about 3.7M rows, every day)
    raw.hn_items          Hacker News items, 2022-01-01 to 2022-11-15 (about 3.9M rows); the
                          source stops there, so the replay continues for four months without it

It is copied once into ``<dir>/warehouse.duckdb``; later runs reuse it (``--fresh`` copies again).
The project runs on that local DuckDB file: a plan for the first 14 days, then ``sqlmesh run``
for every day up to 2023-03-12. Each run takes well under a second. It then prints, for every
audit and monitor series, on how many days it fired and on which.

Models use the package's audits with their defaults, plus a second use with the opt-in settings
(``seasonality := day_of_week``, ``min_rows``), so the two can be compared.
"""

from __future__ import annotations

import argparse
import collections
import datetime
import os
import shutil
import sys
import time
from pathlib import Path

FIRST_DAY = datetime.date(2022, 1, 1)
LAST_RUN = datetime.date(2023, 3, 12)

CONFIG = """
from sqlmesh.core.config import Config, DuckDBConnectionConfig, GatewayConfig, ModelDefaultsConfig
from sqlmesh_observability import install

config = install(
    Config(
        gateways={"local": GatewayConfig(
            connection=DuckDBConnectionConfig(database=__WAREHOUSE__),
            state_connection=DuckDBConnectionConfig(database=__STATE__),
        )},
        default_gateway="local",
        model_defaults=ModelDefaultsConfig(dialect="duckdb", start="2022-01-01"),
    ),
    "local",
    monitors={
        "volume": True,
        "freshness": {"columns": {"sr_requests": "created_date", "hn_items": "created_at",
                                  "sr_daily_by_type": "day", "hn_daily": "day"}},
        "schema": True,
        "columns": {"sr_requests": {"null_rate": ["closed_date", "borough"]},
                    "hn_items": {"mean": ["score"], "null_rate": ["author"]}},
    },
    console_summary=False,
)
"""

WEEKLY = "seasonality := 'day_of_week'"

MODELS = {
    "sr_requests": f"""
MODEL (
  name replay.sr_requests,
  owner 'city-ops',
  kind INCREMENTAL_BY_TIME_RANGE (time_column created_date, batch_size 1),
  cron '@daily',
  audits (
    volume_anomaly(time_column := created_date, source := replay.sr_requests),
    volume_anomaly(time_column := created_date, source := replay.sr_requests, {WEEKLY}),
    dimension_anomaly(dimension := borough, time_column := created_date,
                      source := replay.sr_requests),
    dimension_anomaly(dimension := borough, time_column := created_date,
                      source := replay.sr_requests, min_rows := 100),
    column_anomaly(column := closed_date, metric := null_rate, time_column := created_date,
                   source := replay.sr_requests),
    freshness_anomaly(time_column := created_date, source := replay.sr_requests,
                      warn_after_hours := 36)
  )
);
SELECT * FROM raw.service_requests WHERE created_date BETWEEN @start_ts AND @end_ts
""",
    "sr_daily_by_type": """
MODEL (
  name replay.sr_daily_by_type,
  owner 'city-ops',
  kind INCREMENTAL_BY_TIME_RANGE (time_column day, batch_size 1),
  cron '@daily',
  audits (
    volume_anomaly(time_column := day, source := replay.sr_daily_by_type),
    column_anomaly(column := requests, metric := mean, time_column := day,
                   source := replay.sr_daily_by_type)
  )
);
SELECT CAST(created_date AS DATE) AS day, complaint_type, COUNT(*) AS requests
FROM replay.sr_requests WHERE created_date BETWEEN @start_ts AND @end_ts
GROUP BY 1, 2
""",
    "sr_complaint_types": """
MODEL (name replay.sr_complaint_types, owner 'city-ops', kind FULL, cron '@daily');
SELECT complaint_type, COUNT(*) AS requests, MAX(created_date) AS last_seen
FROM replay.sr_requests GROUP BY 1
""",
    "hn_items": f"""
MODEL (
  name replay.hn_items,
  owner 'community',
  kind INCREMENTAL_BY_TIME_RANGE (time_column created_at, batch_size 1),
  cron '@daily',
  audits (
    volume_anomaly(time_column := created_at, source := replay.hn_items),
    volume_anomaly(time_column := created_at, source := replay.hn_items, {WEEKLY}),
    dimension_anomaly(dimension := type, time_column := created_at, source := replay.hn_items),
    dimension_anomaly(dimension := type, time_column := created_at, source := replay.hn_items,
                      min_rows := 100),
    column_anomaly(column := score, metric := mean, time_column := created_at,
                   source := replay.hn_items),
    freshness_anomaly(time_column := created_at, source := replay.hn_items,
                      warn_after_hours := 36)
  )
);
SELECT * FROM raw.hn_items WHERE created_at BETWEEN @start_ts AND @end_ts
""",
    "hn_daily": """
MODEL (
  name replay.hn_daily,
  owner 'community',
  kind INCREMENTAL_BY_TIME_RANGE (time_column day, batch_size 1),
  cron '@daily',
  audits (volume_anomaly(time_column := day, source := replay.hn_daily))
);
SELECT CAST(created_at AS DATE) AS day,
  COUNT(*) FILTER (WHERE type = 'story') AS stories,
  COUNT(*) FILTER (WHERE type = 'comment') AS comments,
  AVG(score) FILTER (WHERE type = 'story') AS avg_story_score
FROM replay.hn_items WHERE created_at BETWEEN @start_ts AND @end_ts
GROUP BY 1
""",
    "hn_top_authors": """
MODEL (name replay.hn_top_authors, owner 'community', kind FULL, cron '@daily');
SELECT author, COUNT(*) AS items FROM replay.hn_items WHERE author IS NOT NULL
GROUP BY 1 ORDER BY 2 DESC LIMIT 100
""",
}


def copy_data(warehouse: Path) -> None:
    import duckdb

    if not os.environ.get("MOTHERDUCK_TOKEN"):
        sys.exit("set MOTHERDUCK_TOKEN to copy the sample data (or reuse an existing warehouse)")
    started = time.time()
    connection = duckdb.connect("md:")
    connection.execute(f"ATTACH '{warehouse}' AS wh")
    connection.execute("CREATE SCHEMA wh.raw")
    connection.execute(
        """
        CREATE TABLE wh.raw.service_requests AS
        SELECT unique_key, created_date, closed_date, agency, complaint_type, borough, status,
               open_data_channel_type
        FROM sample_data.nyc.service_requests
        WHERE created_date >= '2022-01-01' AND created_date < '2023-03-12'
        """
    )
    connection.execute(
        """
        CREATE TABLE wh.raw.hn_items AS
        SELECT id, type, "by" AS author, "timestamp" AS created_at, score, dead, deleted, parent,
               descendants
        FROM sample_data.hn.hacker_news
        WHERE "timestamp" < '2022-11-16'
        """
    )
    connection.close()
    print(f"copied the sample data in {time.time() - started:.0f}s", flush=True)


def reset(directory: Path) -> None:
    """Keep the raw data; drop everything the project and the package wrote."""
    import duckdb

    shutil.rmtree(directory / "project", ignore_errors=True)
    (directory / "state.duckdb").unlink(missing_ok=True)
    connection = duckdb.connect(str(directory / "warehouse.duckdb"))
    schemas = connection.execute(
        "SELECT DISTINCT schema_name FROM duckdb_schemas() "
        "WHERE database_name = 'warehouse' AND schema_name NOT IN ('raw', 'main')"
        " AND NOT internal"
    ).fetchall()
    for (schema,) in schemas:
        connection.execute(f'DROP SCHEMA "{schema}" CASCADE')
    connection.close()


def build(directory: Path) -> Path:
    from sqlmesh_observability.audits import copy_audits

    root = directory / "project"
    (root / "models").mkdir(parents=True)
    (root / "config.py").write_text(
        CONFIG.replace("__WAREHOUSE__", repr(str(directory / "warehouse.duckdb"))).replace(
            "__STATE__", repr(str(directory / "state.duckdb"))
        )
    )
    copy_audits(root)
    for name, sql in MODELS.items():
        (root / "models" / f"{name}.sql").write_text(sql.strip() + "\n")
    return root


def replay(root: Path, until: datetime.date) -> None:
    import logging

    from sqlmesh.core.context import Context

    # SQLMesh logs every non-blocking audit failure with its full query; the summary covers them.
    logging.getLogger("sqlmesh").setLevel(logging.ERROR)
    context = Context(paths=str(root))
    started = time.time()
    first_run = FIRST_DAY + datetime.timedelta(days=14)
    context.plan("prod", auto_apply=True, no_prompts=True, execution_time=first_run.isoformat())
    day = first_run + datetime.timedelta(days=1)
    while day <= until:
        context.run(execution_time=day.isoformat())
        if day.day == 1:
            print(f"  {day:%Y-%m} ({time.time() - started:.0f}s)", flush=True)
        day += datetime.timedelta(days=1)
    context.close()
    print(f"replayed to {until} in {time.time() - started:.0f}s", flush=True)


def _day(text: str) -> datetime.date:
    return datetime.date.fromisoformat(text[:10])


def _days_text(days: list) -> str:
    shown = ", ".join(f"{d:%m-%d %a}" for d in days[:8])
    return shown + (f", … (+{len(days) - 8})" if len(days) > 8 else "")


def summarize(directory: Path) -> None:
    import duckdb

    from sqlmesh_observability.reader import load_report_data
    from sqlmesh_observability.summary import health

    connection = duckdb.connect(str(directory / "warehouse.duckdb"), read_only=True)
    rows = connection.execute(
        """
        SELECT split_part(model_name, '.', 3), audit_name, args_json,
               COUNT(*), list(interval_start ORDER BY interval_start)
                 FILTER (WHERE status = 'fail')
        FROM observability.audit_results
        GROUP BY ALL ORDER BY ALL
        """
    ).fetchall()
    connection.close()
    print("\nAudits: days failed / days checked")
    for model, audit, args, checked, failed in rows:
        failed = [d.date() for d in failed or []]
        extra = [a for a in ("day_of_week", "min_rows") if a in (args or "")]
        label = f"{model.strip(chr(34))} {audit}" + (f" ({', '.join(extra)})" if extra else "")
        print(f"  {label:58} {len(failed):3} / {checked}  {_days_text(failed)}")

    data = load_report_data(directory / "project")
    print("\nMonitors: points flagged / points")
    for model in data.models:
        for series in model.metrics:
            flagged = [_day(p.interval_start) for p in series.points if p.anomaly]
            name = series.metric_name + (f"({series.column_name})" if series.column_name else "")
            label = f"{model.model_name.split('.')[-1].strip(chr(34))} {name}"
            print(f"  {label:58} {len(flagged):3} / {len(series.points)}  {_days_text(flagged)}")

    status = health(data)
    print(f"\nOpen issues at the end: {len(status.issues)}")
    for issue in status.issues:
        print(f"  {issue.model_name.split('.')[-1]} {issue.signal}: {issue.when}")
    counts = collections.Counter({k: v for k, v in status.counts.items()})
    print(f"Models: {counts['fail']} failing, {counts['warn']} warning, {counts['pass']} passing")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("dir", type=Path, help="working directory (kept between runs)")
    parser.add_argument("--until", type=datetime.date.fromisoformat, default=LAST_RUN)
    parser.add_argument("--fresh", action="store_true", help="copy the sample data again")
    parser.add_argument("--summary-only", action="store_true", help="only summarize the last run")
    args = parser.parse_args()
    directory: Path = args.dir.resolve()
    if not args.summary_only:
        directory.mkdir(parents=True, exist_ok=True)
        warehouse = directory / "warehouse.duckdb"
        if args.fresh:
            shutil.rmtree(directory, ignore_errors=True)
            directory.mkdir(parents=True)
        if not warehouse.exists():
            copy_data(warehouse)
        reset(directory)
        replay(build(directory), args.until)
    summarize(directory)


if __name__ == "__main__":
    main()
