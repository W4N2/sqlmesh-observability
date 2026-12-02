# Performance

The package does its work when each plan or run finishes: it writes the log and, with
`monitors`, measures the tables that were just built. SQLMesh waits for that before the command
returns. This page shows what that costs on a realistic project, and how to measure your own.

## Measured cost

A generated project of 550 models, run with `scripts/benchmark.py`:

- 99 incremental staging models over 25 source tables that are not declared in SQLMesh;
- 198 incremental models joining two of them;
- 198 full-refresh rollups;
- 55 views;
- built-in audits on most models and an owner on every model.

The monitors mode turns on `volume`, `freshness`, and `schema`. "Package time" is the time
SQLMesh's own thread spent in the package, including the wait for the log write: the cost the
package adds to that command.

**MotherDuck** (every query is a network round trip, as on any cloud warehouse; 7 days of
history):

| | SQLMesh alone | With the log | With the log and monitors |
| --- | --- | --- | --- |
| Backfill plan | 172s | +2.3s package time | +6.8s package time |
| Daily run | 78s | +1.1s | +4.5s |
| Warehouse queries per daily run | 4,606 | +9 | +43 |

**DuckDB** (a local file; 30 days of history):

| | SQLMesh alone | With the log | With the log and monitors |
| --- | --- | --- | --- |
| Backfill plan | 16.4s | +0.4s package time | +2.2s package time |
| Daily run | 7.1s | +0.7s | +2.0s |

`sqlmesh-observe status` and `report` took about 3 seconds on this project, on both.

Wall-clock times on a shared machine vary by several seconds from one run to the next, more
than the package adds. The package time above is measured inside the process and does not
depend on what else the machine is doing.

## Where the time goes

- **The log.** A few inserts per plan or run, whatever the project's size.
- **Volume and freshness.** One query per 50 tables measured, not one per table, so the count
  stays small on large projects. Each table's row count is still filtered to the interval that
  ran.
- **First sight of a table.** When a model reads a source SQLMesh does not know the columns of,
  its time column's type is not declared. The package then describes the table the first time it
  measures it and remembers the type in `time_columns`. That is most of the extra queries in a
  plan that creates many tables. Later runs do not repeat it.
- **Column monitors** (`monitors={"columns": ...}`) run one query per configured model.

## On DuckDB and MotherDuck

SQLMesh uses one connection per database on these engines, and the package uses the same one. A
plan or run therefore waits for the package's write to finish, however long it takes. On other
engines the wait is capped at 60 seconds, and a write still running then finishes in the
background.

## Measuring your own

The benchmark builds the project, runs it with and without the package, and prints the tables
above:

```bash
python scripts/benchmark.py --models 550 --days 30 --runs 3
MOTHERDUCK_TOKEN=... python scripts/benchmark.py --target motherduck --days 7 --runs 2
```

To see the cost on your own project, time a run with and without `install()` in `config.py`.
SQLMesh's log files (`logs/` in the project, or `sqlmesh --log-file-dir`) name each line's thread,
and the package's writes run on `sqlmesh-observability-writer`.
