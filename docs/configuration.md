# Configuration

Everything is configured with one call in `config.py`:

```python
from sqlmesh_observability import install

config = install(
    config,                 # your SQLMesh Config
    "warehouse",            # gateway whose warehouse holds the log
    schema="observability",
    monitors={...},         # optional passive monitors
    sample_rows=0,          # failing rows to keep per failed audit
    alert_target=None,      # notification target for `sqlmesh-observe monitor`
    console_summary=True,   # print anomalies and schema changes after a plan or run
    enabled=True,           # False records nothing
)
```

`install()` returns the same `Config` object.

## Arguments

| Argument | Default | Meaning |
| --- | --- | --- |
| `config` | required | The project's SQLMesh `Config`. |
| `connection` | required | Name of a gateway in `config`. Its warehouse holds the observability tables. Nothing connects until the first plan or run finishes. |
| `schema` | `"observability"` | Schema for the package's tables, or `catalog.schema`. |
| `monitors` | off | Passive metrics recorded after each plan or run. See [Passive monitors](monitors.md). |
| `sample_rows` | `0` | When an audit fails, keep up to this many of its failing rows as JSON in `audit_samples`. The audit query is run again on the default gateway to get them. `0` turns this off. |
| `alert_target` | `None` | Where `sqlmesh-observe monitor` sends alerts: `SlackAlerts(...)`, or any SQLMesh notification target. See [Alerts](alerts.md). |
| `console_summary` | `True` | After a plan or run, print a short summary when the passive monitors find an anomaly or a schema change in it. Nothing is printed when there is no news. See [the CLI reference](cli.md#during-sqlmesh-plan-and-sqlmesh-run). |
| `enabled` | `True` | `False` records nothing. See [Store less, or nothing](#store-less-or-nothing). |

The read-side commands (`report`, `serve`, `monitor`) load the same `config.py`. When `install()`
is called there, they use its gateway and schema unless you pass `--gateway` or `--schema`.

## Store less, or nothing

By default every plan and run is written to the log, whatever its environment.

### Write nothing

Pass `enabled=False` (new in 0.2.0). To choose per process, read an environment variable of your own:

```python
import os

config = install(
    Config(...),
    "warehouse",
    enabled=os.getenv("OBSERVABILITY_ENABLED", "true").lower() == "true",
)
```

```bash
OBSERVABILITY_ENABLED=false sqlmesh plan dev   # nothing is recorded
```

The variable name is only an example: the package does not read it. `enabled` must be `True` or
`False`. Text such as `"false"` raises an error, because Python would treat it as true. Set the
variable before the process starts, and restart a running `sqlmesh ui` after changing it.

With `enabled=False`:

- No tables are created or written by plans and runs, and no passive monitors or console summary
  run.
- The [package audits](audits.md) still run and can still block a plan. They query your models,
  not the log.
- The plans and runs are missing from the report and alerts, and can't be added later.
- `sqlmesh-observe` commands still work on what is already stored, with the same settings.
  `sqlmesh-observe monitor` still saves how far it has alerted, in `alert_watermarks`.

There is no setting per SQLMesh environment: `config.py` loads before SQLMesh chooses one.

### Store less

These settings keep the run log but limit what goes in it:

| To avoid storing | Do this |
| --- | --- |
| Failing rows (`audit_samples`) | Leave `sample_rows` at `0`, the default. |
| Metrics (`metrics`, `time_columns`) | Leave `volume`, `freshness`, and `columns` out of `monitors`. |
| Schema history (`schema_columns`, `schema_changes`) | Leave `schema` out of `monitors`. |

The package still creates every table in its schema except `alert_watermarks`, but the ones
turned off get no new rows. `invocations`, `model_runs`, and `audit_results` are always written.
They include audit SQL (`query_sql`), audit arguments (`args_json`), and error messages, which
can contain literal values from your project or warehouse.

`console_summary=False` only hides the printed summary. It does not stop any writes.

Changing these settings does not delete rows already stored. See
[Warehouse tables](warehouse-tables.md) for what each table holds.

## What `install()` changes

With `enabled=False` it changes nothing. Otherwise:

- It appends one notification target to `config.notification_targets`. That target sends no
  messages. It only marks where each plan or run starts and ends.
- It wraps `get_execution_observer` on the current SQLMesh console instance, so each plan or run
  is observed. It never replaces the console, and it works under `sqlmesh` CLI commands, `sqlmesh
  ui`, and the Python API.
- It never writes SQLMesh state. It owns only its own tables, in its own schema.

Loading `config.py` more than once in a process is safe.

## Install order with other packages

Some packages replace the SQLMesh console from `config.py`. For example, `sqlmesh-openlineage`'s
`install()` swaps in its own console. Call `sqlmesh_observability.install()` after them. If one
runs later anyway, the wrap is re-applied to the new console when the next plan or run starts.

## Failure isolation

Collecting and writing never change the SQLMesh result. An error inside the observer is logged
and ignored. A failed warehouse write shows as a SQLMesh warning, once per distinct error in a
process, and the plan or run still succeeds or fails on its own. See
[Warehouses](warehouses.md) for the grants the log needs. Writes wait at most 60 seconds when the command finishes. Anything not written
by then is retried when the process exits.
