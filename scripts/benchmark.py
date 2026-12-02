"""Measure what the package adds to plan and run time on a realistic generated project.

Builds one SQLMesh project of about 550 models on DuckDB and times the same history three ways:

    off       plain SQLMesh, no install()
    log       install() with the run log only
    monitors  install() with the volume, freshness, and schema monitors

Each mode runs in its own process and its own DuckDB file. For each it records the project load,
a backfill plan, a few daily runs, how long SQLMesh's thread waited on the package's writer, and
how many warehouse queries each side sent (local DuckDB hides round trips; on a cloud warehouse
each query costs roughly 0.1-0.5 s, so the counts matter more than the seconds).

    python scripts/benchmark.py                       # 550 models, 30 days, 3 runs
    python scripts/benchmark.py --models 200 --runs 1 --modes off,monitors
    python scripts/benchmark.py --repeat 3            # each mode three times, interleaved
    MOTHERDUCK_TOKEN=... python scripts/benchmark.py --target motherduck --days 7

"Package time" is measured inside the process: the time SQLMesh's own thread spends in the
package's callbacks, including the wait for the writer. It is what the package adds to a plan or
run, and unlike wall-clock time it barely moves when the machine is busy.

On MotherDuck each mode gets its own database, bench_<mode>_<random>, created and dropped by the
script; SQLMesh state stays in a local file. Every query is a network round trip there, as on any
cloud warehouse.

The project:
    raw         25 source tables, --rows rows a day each
    stg   ~18%  INCREMENTAL_BY_TIME_RANGE on one source; not_null + unique_values
    int   ~36%  INCREMENTAL_BY_TIME_RANGE joining two stg models per customer and day; not_null
    mart  ~36%  FULL, a daily rollup of one to three int models; accepted_range
    view  ~10%  VIEW over one mart
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import random
import shutil
import statistics
import subprocess
import sys
import tempfile
import textwrap
import time
import typing as t
from pathlib import Path

SOURCES = 25
OWNERS = ("growth", "payments", "ops", "finance", "marketing", "platform", "risk", "support")
START = datetime.date(2024, 1, 1)


# --- The project ----------------------------------------------------------------------------------


def _layers(models: int) -> t.Tuple[int, int, int, int]:
    stg = max(2, round(models * 0.18))
    views = max(1, round(models * 0.10))
    rest = models - stg - views
    ints = rest // 2
    return stg, ints, rest - ints, views


def write_project(
    root: Path, models: int, mode: str, seed: int = 7, database: t.Optional[str] = None
) -> t.Dict[str, int]:
    rng = random.Random(seed)
    stg, ints, marts, views = _layers(models)
    (root / "models").mkdir(parents=True)

    def model(name: str, body: str) -> None:
        (root / "models" / f"{name}.sql").write_text(textwrap.dedent(body).strip() + "\n")

    for i in range(stg):
        model(
            f"stg_{i:03d}",
            f"""
            MODEL (
              name stg.stg_{i:03d},
              owner '{OWNERS[i % len(OWNERS)]}',
              kind INCREMENTAL_BY_TIME_RANGE (time_column ds),
              cron '@daily',
              grain id,
              audits (not_null(columns := (id, ds)), unique_values(columns := (id)))
            );
            SELECT ds, id, customer_id, amount, status, updated_at
            FROM raw.src_{i % SOURCES:02d}
            WHERE ds BETWEEN @start_ds AND @end_ds AND id % 4 = {i % 4}
            """,
        )
    for j in range(ints):
        a, b = rng.sample(range(stg), 2)
        model(
            f"int_{j:03d}",
            f"""
            MODEL (
              name int.int_{j:03d},
              owner '{OWNERS[j % len(OWNERS)]}',
              kind INCREMENTAL_BY_TIME_RANGE (time_column ds),
              cron '@daily',
              audits (not_null(columns := (customer_id)))
            );
            WITH a AS (
              SELECT ds, customer_id, SUM(amount) AS amount, COUNT(*) AS orders,
                MAX(updated_at) AS updated_at
              FROM stg.stg_{a:03d}
              WHERE ds BETWEEN @start_ds AND @end_ds
              GROUP BY ds, customer_id
            ), b AS (
              SELECT ds, customer_id, SUM(amount) AS amount
              FROM stg.stg_{b:03d}
              WHERE ds BETWEEN @start_ds AND @end_ds
              GROUP BY ds, customer_id
            )
            SELECT a.ds, a.customer_id, a.amount, a.orders, COALESCE(b.amount, 0) AS other_amount,
              a.updated_at
            FROM a
            LEFT JOIN b ON a.ds = b.ds AND a.customer_id = b.customer_id
            """,
        )
    for k in range(marts):
        parents = rng.sample(range(ints), rng.randint(1, 3))
        union = "\n  UNION ALL\n  ".join(
            f"SELECT ds, amount, orders, updated_at FROM int.int_{p:03d}" for p in parents
        )
        model(
            f"mart_{k:03d}",
            f"""
            MODEL (
              name mart.mart_{k:03d},
              owner '{OWNERS[k % len(OWNERS)]}',
              kind FULL,
              cron '@daily',
              audits (accepted_range(column := revenue, min_v := 0))
            );
            SELECT ds, SUM(amount) AS revenue, SUM(orders) AS orders, MAX(updated_at) AS updated_at
            FROM (
              {union}
            ) AS parts
            GROUP BY ds
            """,
        )
    for m in range(views):
        model(
            f"view_{m:03d}",
            f"""
            MODEL (name report.view_{m:03d}, owner '{OWNERS[m % len(OWNERS)]}', kind VIEW);
            SELECT ds, revenue, orders FROM mart.mart_{rng.randrange(marts):03d} WHERE revenue > 0
            """,
        )

    install = {
        "off": "",
        "log": 'config = install(config, "local")',
        "monitors": (
            'config = install(config, "local", monitors={"volume": True, '
            '"freshness": {"column": "updated_at"}, "schema": True})'
        ),
    }[mode]
    connection = 'DuckDBConnectionConfig(database="warehouse.duckdb")'
    if database:
        connection = (
            f'MotherDuckConnectionConfig(database="{database}", '
            'token=__import__("os").environ["MOTHERDUCK_TOKEN"])'
        )
    (root / "config.py").write_text(
        textwrap.dedent(
            f"""
            from sqlmesh.core.config import (
                Config, DuckDBConnectionConfig, GatewayConfig, ModelDefaultsConfig,
                MotherDuckConnectionConfig,
            )
            from sqlmesh_observability import install  # noqa: F401

            config = Config(
                gateways={{"local": GatewayConfig(
                    connection={connection},
                    state_connection=DuckDBConnectionConfig(database="state.duckdb"),
                )}},
                default_gateway="local",
                model_defaults=ModelDefaultsConfig(dialect="duckdb", start="{START}"),
            )
            {install}
            """
        )
    )
    return {"stg": stg, "int": ints, "mart": marts, "view": views}


def load_sources(adapter: t.Any, first_day: int, last_day: int, rows: int) -> None:
    adapter.execute("CREATE SCHEMA IF NOT EXISTS raw")
    for s in range(SOURCES):
        table = f"raw.src_{s:02d}"
        adapter.execute(
            f"CREATE TABLE IF NOT EXISTS {table} (ds DATE, id BIGINT, customer_id INT, "
            "amount DOUBLE, status VARCHAR, updated_at TIMESTAMP)"
        )
        for day in range(first_day, last_day + 1):
            date = START + datetime.timedelta(days=day - 1)
            adapter.execute(
                f"INSERT INTO {table} SELECT DATE '{date}', {day} * 10000000 + i, "
                f"CAST(hash(i, {s}) % 1000 AS INT), (hash(i, {day}) % 10000) / 100.0, "
                f"CASE WHEN i % 10 = 0 THEN 'refunded' ELSE 'paid' END, "
                f"TIMESTAMP '{date} 12:00:00' FROM range({rows}) AS r(i)"
            )


# --- One mode, in its own process -----------------------------------------------------------------


def measure(root: Path, days: int, runs: int, rows: int) -> t.Dict[str, t.Any]:
    import threading

    from sqlmesh.core.context import Context
    from sqlmesh.core.engine_adapter.base import EngineAdapter

    queries = {"sqlmesh": 0, "package": 0}
    original_execute = EngineAdapter._execute

    def counting_execute(self: t.Any, sql: str, *args: t.Any, **kwargs: t.Any) -> t.Any:
        side = "package" if "observability" in threading.current_thread().name else "sqlmesh"
        queries[side] += 1
        return original_execute(self, sql, *args, **kwargs)

    EngineAdapter._execute = counting_execute  # type: ignore[method-assign]

    waits: t.List[float] = []
    inside: t.List[float] = []  # time on SQLMesh's thread inside the package, wait included
    try:
        from sqlmesh_observability.collector import Collector
        from sqlmesh_observability.writer import Writer

        def timed(method: t.Callable[..., t.Any]) -> t.Callable[..., t.Any]:
            def wrapper(*args: t.Any, **kwargs: t.Any) -> t.Any:
                started = time.perf_counter()
                try:
                    return method(*args, **kwargs)
                finally:
                    inside.append(time.perf_counter() - started)

            return wrapper

        for name in ("arm", "handle", "end"):
            setattr(Collector, name, timed(getattr(Collector, name)))

        original_wait = Writer.submit_and_wait

        def timed_wait(self: t.Any, *args: t.Any, **kwargs: t.Any) -> bool:
            started = time.perf_counter()
            try:
                return original_wait(self, *args, **kwargs)
            finally:
                waits.append(time.perf_counter() - started)

        Writer.submit_and_wait = timed_wait  # type: ignore[method-assign]
    except ImportError:
        pass

    os.chdir(root)
    started = time.perf_counter()
    context = Context(paths=str(root))
    result: t.Dict[str, t.Any] = {"load_s": time.perf_counter() - started}

    load_sources(context.engine_adapter, 1, days, rows)
    queries.update(sqlmesh=0, package=0)
    execution = START + datetime.timedelta(days=days)
    started = time.perf_counter()
    context.plan("prod", auto_apply=True, no_prompts=True, execution_time=str(execution))
    result["plan_s"] = time.perf_counter() - started
    result["plan_wait_s"] = sum(waits)
    result["plan_package_s"] = sum(inside)
    result["plan_queries"] = dict(queries)

    result["run_s"], result["run_wait_s"], result["run_queries"] = [], [], []
    result["run_package_s"] = []
    for n in range(1, runs + 1):
        load_sources(context.engine_adapter, days + n, days + n, rows)
        waits.clear()
        inside.clear()
        queries.update(sqlmesh=0, package=0)
        started = time.perf_counter()
        context.run(execution_time=str(execution + datetime.timedelta(days=n)))
        result["run_s"].append(time.perf_counter() - started)
        result["run_wait_s"].append(sum(waits))
        result["run_package_s"].append(sum(inside))
        result["run_queries"].append(dict(queries))
    context.close()

    if (root / "config.py").read_text().find("install(config") >= 0:
        from sqlmesh_observability.reader import load_report_data
        from sqlmesh_observability.report import write_report
        from sqlmesh_observability.summary import health

        started = time.perf_counter()
        data = load_report_data(root)
        health(data)
        result["status_s"] = time.perf_counter() - started
        started = time.perf_counter()
        write_report(data, root / "report.html")
        result["report_s"] = time.perf_counter() - started + result["status_s"]
        result["report_mb"] = (root / "report.html").stat().st_size / 1e6
    return result


# --- Driver ---------------------------------------------------------------------------------------


def _row(label: str, values: t.Mapping[str, str], modes: t.Sequence[str]) -> str:
    return f"| {label} | " + " | ".join(values.get(m, "-") for m in modes) + " |"


def _median(results: t.Sequence[t.Dict[str, t.Any]], key: str) -> float:
    """Median over every repeat, and over every run for per-run lists."""
    values: t.List[float] = []
    for result in results:
        value = result[key]
        values.extend(value if isinstance(value, list) else [value])
    return statistics.median(values)


def summarize(results: t.Mapping[str, t.List[t.Dict[str, t.Any]]], modes: t.Sequence[str]) -> str:
    base = results.get("off")

    def seconds(key: str) -> t.Dict[str, str]:
        out = {}
        for mode in modes:
            value = _median(results[mode], key)
            text = f"{value:.1f}s"
            if base is not None and mode != "off":
                reference = _median(base, key)
                text += f" ({value - reference:+.1f}s, {(value - reference) / reference:+.0%})"
            out[mode] = text
        return out

    def package(key: str, wall: str) -> t.Dict[str, str]:
        out = {}
        for mode in modes:
            if mode == "off":
                continue
            inside = _median(results[mode], key)
            out[mode] = f"{inside:.1f}s ({inside / _median(results[mode], wall):.0%} of it)"
        return out

    def queries(key: str) -> t.Dict[str, str]:
        out = {}
        for mode in modes:
            last = results[mode][-1][key]
            last = last[-1] if isinstance(last, list) else last
            out[mode] = f"{last['sqlmesh']} / {last['package']}"
        return out

    lines = [
        "| | " + " | ".join(modes) + " |",
        "| --- | " + " | ".join("---" for _ in modes) + " |",
        _row("Load project", seconds("load_s"), modes),
        _row("Backfill plan", seconds("plan_s"), modes),
        _row("Package time in the plan", package("plan_package_s", "plan_s"), modes),
        _row("Daily run", seconds("run_s"), modes),
        _row("Package time in a run", package("run_package_s", "run_s"), modes),
        _row("Queries, plan: SQLMesh / package", queries("plan_queries"), modes),
        _row("Queries, one run: SQLMesh / package", queries("run_queries"), modes),
        _row(
            "`status` / `report`",
            {
                m: f"{_median(results[m], 'status_s'):.1f}s / "
                f"{_median(results[m], 'report_s'):.1f}s"
                for m in modes
                if "status_s" in results[m][0]
            },
            modes,
        ),
    ]
    return "\n".join(lines)


def _motherduck(sql: str) -> None:
    import duckdb

    connection = duckdb.connect("md:")
    try:
        connection.execute(sql)
    finally:
        connection.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--models", type=int, default=550)
    parser.add_argument("--days", type=int, default=30, help="Days of history to backfill.")
    parser.add_argument("--runs", type=int, default=3, help="Daily runs after the backfill.")
    parser.add_argument("--rows", type=int, default=1000, help="Rows per source per day.")
    parser.add_argument("--modes", default="off,log,monitors")
    parser.add_argument("--repeat", type=int, default=1, help="Measure each mode this many times.")
    parser.add_argument("--target", choices=("duckdb", "motherduck"), default="duckdb")
    parser.add_argument("--keep", type=Path, help="Keep the projects in this directory.")
    parser.add_argument("--json", type=Path, help="Also write the raw results here.")
    parser.add_argument("--child", nargs=2, metavar=("MODE", "ROOT"), help=argparse.SUPPRESS)
    args = parser.parse_args()

    if args.child:
        mode, root = args.child
        print(json.dumps(measure(Path(root), args.days, args.runs, args.rows)))
        return 0

    modes = [m.strip() for m in args.modes.split(",") if m.strip()]
    workdir = args.keep or Path(tempfile.mkdtemp(prefix="sqlmesh-obs-bench-"))
    results: t.Dict[str, t.List[t.Dict[str, t.Any]]] = {mode: [] for mode in modes}
    suffix = os.urandom(3).hex()
    for attempt in range(args.repeat):
        for mode in modes:  # interleaved, so a busy spell hits every mode alike
            root = workdir / mode
            shutil.rmtree(root, ignore_errors=True)
            database = None
            if args.target == "motherduck":
                database = f"bench_{mode}_{suffix}"
                _motherduck(f"CREATE OR REPLACE DATABASE {database}")
            layers = write_project(root, args.models, mode, database=database)
            print(
                f"{mode} ({attempt + 1}/{args.repeat}): {sum(layers.values())} models {layers}",
                file=sys.stderr,
                flush=True,
            )
            try:
                child = subprocess.run(
                    [
                        sys.executable,
                        __file__,
                        "--days",
                        str(args.days),
                        "--runs",
                        str(args.runs),
                        "--rows",
                        str(args.rows),
                        "--child",
                        mode,
                        str(root),
                    ],
                    capture_output=True,
                    text=True,
                    env={**os.environ, "MAX_FORK_WORKERS": os.environ.get("MAX_FORK_WORKERS", "1")},
                )
            finally:
                if database:
                    _motherduck(f"DROP DATABASE IF EXISTS {database}")
            if child.returncode != 0:
                log = workdir / f"{mode}-stderr.log"
                log.write_text(child.stderr)
                print(child.stderr[-4000:], file=sys.stderr)
                print(f"Full output: {log}", file=sys.stderr)
                return 1
            results[mode].append(json.loads(child.stdout.strip().splitlines()[-1]))
    print(summarize(results, modes))
    if args.json:
        args.json.write_text(json.dumps(results, indent=2))
    if not args.keep:
        shutil.rmtree(workdir, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
