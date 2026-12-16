# CLI reference

The package installs one command, `sqlmesh-observe`.

| Command | What it does |
| --- | --- |
| [`status`](#status) | Show model health and open issues in the terminal, or one model in detail. |
| [`report`](#report) | Write the report as one offline HTML file. |
| [`serve`](#serve) | Serve the report as a read-only web app. |
| [`monitor`](#monitor) | Send one grouped message per owner for new issues. |
| [`init-audits`](#init-audits) | Copy the package audits into a project. |

Output looks like SQLMesh's own: colour and symbols in a terminal, and plain text when piped or
in CI. `NO_COLOR=1` turns colour off. Errors go to stderr and say what to do next.

## Shared options

`status`, `report`, `serve`, and `monitor` read the warehouse log and SQLMesh state. They take
the same options:

| Option | Default | Meaning |
| --- | --- | --- |
| `--path` | `.` | Directory containing `config.py`. Model files are not needed, and no SQLMesh `Context` is created. |
| `--gateway` | the gateway given to `install()`, else `default_gateway` | Gateway holding the observability tables. |
| `--schema` | the schema given to `install()`, else `observability` | Schema holding the observability tables. |
| `--environment` | `prod` | Environment to show. |

SQLMesh state is read from the project's default gateway first, then from `--gateway`. None of
these commands write to SQLMesh state. Only `monitor` writes to the warehouse, and only to its
`alert_watermarks` table.

If the schema has no log yet, these commands exit 1:

```text
Error: no observability log in schema 'observability'.
Run a plan or run with install() in config.py first, or point --gateway and --schema at the log.
```

## `status`

```bash
sqlmesh-observe status [MODEL] [shared options] [--fail-on blocking|any|never] [--json]
```

Without a model, it shows model counts, the last plan or run, and every open issue. An audit's
issue is open if it failed in the latest plan or run that checked that audit; an older failure
stays in the history and the report, but is no longer open. A model that failed for another reason
has an open `model run` issue, or `table setup` if SQLMesh could not create or migrate its table,
until it next succeeds. A metric's issue is open if its latest point is an anomaly. Repeats of one
audit or metric over several intervals are collapsed into one row:

```text
prod · gateway local · schema observability · 3 models · read in 0.3s

Models     ✗ 1 failing   ⚠ 1 warning   ✓ 1 passing
Last run   ✗ plan failure · 2024-01-16 18:00 · 15 batches, 15 failed · 0.2s

Open issues  3
   Model             Issue                                  Intervals             Kind          Detail
✗  db.shop.payments  not_null(columns := (amount))          2024-01-01 → 15 (15)  blocking      15 rows
⚠  db.shop.orders    volume_anomaly(time_column := ds)      2024-01-15            non-blocking  1 row
⚠  db.shop.orders    row_count anomaly                      2024-01-15            anomaly       500 (expected 10)
```

With a model, it shows that model's open issues, each audit's latest result, its monitors with a
trend line, recent schema changes, and its last 10 runs. The name can be the full name, the name
without the catalog, or the table name alone (`db.shop.orders`, `shop.orders`, or `orders`). An
unknown or ambiguous name exits 2 and lists the matching models.

`--fail-on` sets the exit code, for CI: `blocking` (the default) exits 1 when a model has a
blocking audit failure, an audit error, or a failed run, `any` also when a model has a warning or
anomaly, and `never` always exits 0. `--json` prints the same information as JSON.

## `report`

```bash
sqlmesh-observe report [shared options] [-o OUTPUT] [--history N] [--open]
```

Writes the report to `OUTPUT` (default `report.html`), creating parent directories if needed,
then prints the same health summary as `status` (up to 5 issues), the file's path and size.
`--open` opens it in your browser. `--history` sets how many of each model's latest intervals
the page keeps (default 30); see [History window](report.md#history-window).

If SQLMesh state for the environment cannot be read, the report still writes, prints a warning,
and shows only the latest invocation that targeted the environment. See
[Report and app](report.md).

## `serve`

```bash
sqlmesh-observe serve [shared options] [--host HOST] [--port PORT] [--history N]
```

Runs the read-only web app with uvicorn and prints the address. The defaults are
`--host 127.0.0.1`, `--port 8000`, and `--history 30`. Each page load reads the log again.
It needs the `serve` extra (`pip install "sqlmesh-observability[serve]"`). Without it, the command
exits 1 and says so. See [Report and app](report.md#web-app).

## `monitor`

```bash
sqlmesh-observe monitor [shared options] [--dry-run] [--fail-on blocking|any|never] [--json]
```

Sends one message per model owner for audit failures, failed models, and anomalies that are new
since the last successful run, through the `alert_target` given to `install()`, and prints what it
sent:

```text
prod · gateway local · schema observability

✗ 1 new issue in prod for payments (15 intervals)
   Model             Issue                          Intervals             Kind      Detail
✗  db.shop.payments  not_null(columns := (amount))  2024-01-01 → 15 (15)  blocking  15 rows

✓ Sent 1 issue for payments via TeamChat
```

With no target it prints the issues instead, and marks them as seen. When nothing is new it
prints `✓ No new issues in prod`.

`--dry-run` shows what would be sent without sending it or moving the watermark. `--fail-on`
exits 1 when the new issues include a blocking failure or an error (`blocking`) or anything
(`any`); the default is `never`. `--json` prints the issues and what was sent as JSON.

A send that raises exits 1 and leaves the watermark where it was, so the next run sends the same
issues again. See [Alerts](alerts.md).

## `init-audits`

```bash
sqlmesh-observe init-audits [--path PATH] [--force]
```

Copies `volume_anomaly.sql`, `freshness_anomaly.sql`, and `column_anomaly.sql` into
`<path>/audits/`, and the macros they call into `<path>/macros/observability_audits.py`. It lists
each file as `written`, `unchanged`, or `overwritten`.

If a file exists with different contents, for example because you edited it, the command lists it
as `differs`, writes nothing, and exits 1. `--force` overwrites it. Run `init-audits --force`
after upgrading the package to pick up new or changed audits.

## During `sqlmesh plan` and `sqlmesh run`

The package prints nothing while things go well. When a passive monitor finds an anomaly or a
schema change in the plan or run that just finished, a short summary follows SQLMesh's output:

```text
sqlmesh-observability: 1 anomaly, 1 schema change
  ⚠ db.shop.orders  row_count 500 on 2024-01-15 (expected 10)
  ↻ db.shop.orders  added_col added (INTEGER)
  → sqlmesh-observe status db.shop.orders
```

`install(..., console_summary=False)` turns it off. If the log cannot be written, SQLMesh shows a
warning instead; see [Failure isolation](configuration.md#failure-isolation).
