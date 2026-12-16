# sqlmesh-observability

[![PyPI](https://img.shields.io/pypi/v/sqlmesh-observability)](https://pypi.org/project/sqlmesh-observability/)
[![Python](https://img.shields.io/pypi/pyversions/sqlmesh-observability)](https://pypi.org/project/sqlmesh-observability/)
[![CI](https://github.com/W4N2/sqlmesh-observability/actions/workflows/ci.yml/badge.svg)](https://github.com/W4N2/sqlmesh-observability/actions/workflows/ci.yml)
[![License](https://img.shields.io/badge/license-Apache%202.0-blue)](https://github.com/W4N2/sqlmesh-observability/blob/main/LICENSE)

Data observability for [SQLMesh](https://github.com/SQLMesh/sqlmesh): a log of every run and
audit in your warehouse, anomaly audits that can block a bad plan, passive volume, freshness, and
schema monitors, and a report that stays usable at 1,500 models. It is a package you add to
`config.py`. SQLMesh itself is not changed.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/W4N2/sqlmesh-observability/main/docs/images/dashboard-dark.png">
  <img alt="The report dashboard for a 1,500-model project: audit results, model health, signal counts, daily trends, and open issues" src="https://raw.githubusercontent.com/W4N2/sqlmesh-observability/main/docs/images/dashboard.png">
</picture>

**[Live demo report](https://w4n2.github.io/sqlmesh-observability/demo/index.html)** ·
[1,500-model demo](https://w4n2.github.io/sqlmesh-observability/demo/scale.html) ·
[Documentation](https://w4n2.github.io/sqlmesh-observability/)

> **Beta.** Breaking changes are still possible before 1.0 and are marked in the
> [changelog](https://github.com/W4N2/sqlmesh-observability/blob/main/CHANGELOG.md). It needs
> SQLMesh 0.237.0 or newer, the first release with the execution-observation API.

## What it does

- **Logs every run.** Each plan and run writes its model runs and audit results to an
  `observability` schema in your warehouse, keyed by model version.
- **Gates on anomalies.** `volume_anomaly`, `freshness_anomaly`, `column_anomaly`, and
  `dimension_anomaly` are SQLMesh audits that learn from your data's history and can stop a plan
  before it reaches prod.
- **Fills SQLMesh's audit gaps.** `relationships` (referential integrity) and
  `row_count_matches` audits, and a
  [map from every dbt, dbt_utils, dbt_expectations, and Elementary test](https://w4n2.github.io/sqlmesh-observability/dbt-tests/)
  to the SQLMesh audit that does the same job.
- **Watches passively.** Row counts, freshness lag, column null rates and means, and schema
  changes are recorded on every run and scored for anomalies when you read them.
- **Reports.** `sqlmesh-observe status` shows health and open issues in the terminal;
  `sqlmesh-observe report` writes one offline HTML file, and `sqlmesh-observe serve` serves the
  same page as a read-only web app.
- **Alerts.** `sqlmesh-observe monitor` sends one grouped message per model owner for new prod
  failures and anomalies: to Slack with the built-in `SlackAlerts`, or through any SQLMesh
  notification target.

| | |
| --- | --- |
| [![A model page: interval health and metric charts with expected bands and anomaly markers](https://raw.githubusercontent.com/W4N2/sqlmesh-observability/main/docs/images/model.png)](https://raw.githubusercontent.com/W4N2/sqlmesh-observability/main/docs/images/model.png) | [![The lineage graph around one model, with failing audits named on each card](https://raw.githubusercontent.com/W4N2/sqlmesh-observability/main/docs/images/lineage.png)](https://raw.githubusercontent.com/W4N2/sqlmesh-observability/main/docs/images/lineage.png) |
| **Model pages:** interval health, and each metric against its expected band, with anomalies marked. | **Lineage** from SQLMesh state, with each model's failures on its card and how much sits downstream. |
| [![The models list for 1,500 models, with status, owner, interval health, and downstream counts](https://raw.githubusercontent.com/W4N2/sqlmesh-observability/main/docs/images/models.png)](https://raw.githubusercontent.com/W4N2/sqlmesh-observability/main/docs/images/models.png) | [![The incidents list with blocking and non-blocking audit failures](https://raw.githubusercontent.com/W4N2/sqlmesh-observability/main/docs/images/incidents.png)](https://raw.githubusercontent.com/W4N2/sqlmesh-observability/main/docs/images/incidents.png) |
| **Every model** in one list that filters, sorts, and stays fast at 1,500 models. | **Incidents**, blocking and non-blocking, with sample rows and the audit query one click away. |

## Quick start

```bash
pip install sqlmesh-observability
pip install "sqlmesh-observability[serve]"   # optional: the web app
```

Wrap your config with `install()`, naming the gateway whose warehouse holds the log:

```python
# config.py
import os

from sqlmesh.core.config import Config
from sqlmesh_observability import SlackAlerts, install

config = install(
    Config(...),
    "warehouse",
    monitors={                                   # optional passive monitors
        "volume": True,
        "freshness": {"column": "updated_at"},
        "schema": True,
    },
    alert_target=SlackAlerts(webhook_url=os.environ["SLACK_WEBHOOK_URL"]),  # optional
)
```

Then use SQLMesh as usual, and open the report:

```bash
sqlmesh plan                              # the log is written as it runs
sqlmesh-observe status                    # health and open issues in the terminal
sqlmesh-observe report -o report.html --open
sqlmesh-observe monitor                   # alert owners about new prod issues (run on a schedule)
```

To block a plan on an anomaly, copy the audits into your project (`sqlmesh-observe init-audits`)
and add them to a model:

```sql
MODEL (
  name analytics.orders,
  kind INCREMENTAL_BY_TIME_RANGE (time_column order_date),
  audits (
    volume_anomaly(time_column := order_date, source := analytics.orders)
  )
);
```

The [Getting started](https://w4n2.github.io/sqlmesh-observability/getting-started/) guide walks
through all of it.

## Warehouses

| Warehouse | Status | Tested |
| --- | :-: | --- |
| DuckDB | ✅ | Every push, in CI |
| Postgres | ✅ | Every push, in CI |
| Snowflake | ✅ | By hand, on a real account |
| BigQuery | ✅ | By hand, on a real project |
| MotherDuck | ✅ | By hand, on a real account |
| ClickHouse | ⚠️ | Not yet; the log writer likely needs changes |

Not tested yet: GCP Postgres, Databricks, Redshift, Trino, Spark, Athena, MSSQL, Azure SQL,
Fabric, MySQL, StarRocks, RisingWave, and Db2.
[Warehouses](https://w4n2.github.io/sqlmesh-observability/warehouses/) has the full list, and the
grants and login setup for each. SQLMesh state can live anywhere SQLMesh supports; the package
reads it only through SQLMesh's state reader and never writes to it.

## Documentation

| Guide | Covers |
| --- | --- |
| [Getting started](https://w4n2.github.io/sqlmesh-observability/getting-started/) | Requirements, installation, first report |
| [How it works](https://w4n2.github.io/sqlmesh-observability/how-it-works/) | What `install()` hooks into, and what it never touches |
| [Configuration](https://w4n2.github.io/sqlmesh-observability/configuration/) | Every `install()` argument |
| [Audits](https://w4n2.github.io/sqlmesh-observability/audits/) | `volume_anomaly`, `freshness_anomaly`, `column_anomaly`, `dimension_anomaly`, `relationships`, `row_count_matches` |
| [Coming from dbt](https://w4n2.github.io/sqlmesh-observability/dbt-tests/) | Each dbt, dbt_utils, dbt_expectations, and Elementary test, and its SQLMesh audit |
| [Passive monitors](https://w4n2.github.io/sqlmesh-observability/monitors/) | Volume, freshness, schema, and column metrics, and how they are scored |
| [Report and app](https://w4n2.github.io/sqlmesh-observability/report/) | The views, lineage, and deploying `serve` |
| [Alerts](https://w4n2.github.io/sqlmesh-observability/alerts/) | `monitor`, Slack, other notification targets, and grouping |
| [CLI reference](https://w4n2.github.io/sqlmesh-observability/cli/) | `status`, `report`, `serve`, `monitor`, `init-audits` |
| [Warehouses](https://w4n2.github.io/sqlmesh-observability/warehouses/) | Supported warehouses, grants, login, and table name case |
| [Warehouse tables](https://w4n2.github.io/sqlmesh-observability/warehouse-tables/) | The tables the package writes |
| [Performance](https://w4n2.github.io/sqlmesh-observability/performance/) | What it adds to plans and runs, measured on 550 models |
| [Known limitations](https://w4n2.github.io/sqlmesh-observability/limitations/) | What isn't covered yet |

## How it works

`install()` adds a notification target and wraps the SQLMesh console's execution observer, on
that one console instance. As SQLMesh works, the observer copies plain facts: model, version,
interval, audit result. When each plan or run finishes, they are written to the package's own
tables. If a write fails, SQLMesh shows a warning and the run carries on.

The report, app, and alerts join those rows to SQLMesh state. A version built in dev and promoted
to prod counts as prod, and a dev-only failure never shows up in prod.

## Contributing

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
scripts/ci.sh        # lint, types, and the test suite
```

See [CONTRIBUTING.md](https://github.com/W4N2/sqlmesh-observability/blob/main/CONTRIBUTING.md)
for the commit rules and the live warehouse tests, and
[CHANGELOG.md](https://github.com/W4N2/sqlmesh-observability/blob/main/CHANGELOG.md) for release
notes. [AGENTS.md](https://github.com/W4N2/sqlmesh-observability/blob/main/AGENTS.md) has guidance
for coding agents.

## Security

[SECURITY.md](https://github.com/W4N2/sqlmesh-observability/blob/main/SECURITY.md) covers how to
report a vulnerability, how releases are protected, and how to check one before you install it.

## License

Apache License 2.0. See [LICENSE](https://github.com/W4N2/sqlmesh-observability/blob/main/LICENSE)
and [NOTICE](https://github.com/W4N2/sqlmesh-observability/blob/main/NOTICE).
