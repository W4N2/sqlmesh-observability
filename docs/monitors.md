# Passive monitors

Passive monitors record a metric for every interval a plan or run builds. They never block a
deploy: anomalies are scored when you read the report or run `monitor`, not when SQLMesh runs. To
stop a deploy on an anomaly, use the [audits](audits.md).

They are off unless you pass `monitors` to `install()`:

```python
config = install(
    config,
    "warehouse",
    monitors={
        "volume": True,
        "freshness": {"column": "updated_at", "columns": {"analytics.orders": "order_ts"}},
        "schema": True,
        "columns": {"orders": {"null_rate": ["status"], "mean": ["amount"]}},
    },
)
```

Unknown keys are ignored with a warning.

## `volume`

`COUNT(*)` for each interval that was built, using SQLMesh's own interval filter on the physical
table. For a model without a time column, it counts the whole table. VIEW, EMBEDDED, and EXTERNAL
models are skipped. Stored as metric `row_count`.

## `freshness`

`execution_time - MAX(column)` in seconds, over the whole table. Stored as metric
`freshness_lag_seconds`.

| Key | Meaning |
| --- | --- |
| `column` | Timestamp column to check in every model that has it. |
| `columns` | Per-model overrides, `{"<model>": "<column>"}`. |

Models that have neither column are skipped.

## `schema`

The declared columns of every snapshot SQLMesh creates or migrates, and how they differ from the
snapshot's ancestor: columns `added`, `removed`, or `retyped`. It includes forward-only changes,
which keep the same version. Stored in `schema_columns` and `schema_changes`.

## `columns`

`null_rate` and `mean` for listed columns only. Nothing else is scanned.

```python
monitors={"columns": {"orders": {"null_rate": ["status"], "mean": ["amount"]}}}
```

- **`null_rate`:** the share of rows in the interval where the column is null, from 0 to 1.
- **`mean`:** the average of the column's non-null values in the interval.

All listed columns of a model are measured in one query per interval. An empty interval, or a
`mean` over only nulls, stores no value. A listed column the model doesn't have gets a row with
an error message, and the other columns are still measured.

Model keys match by name suffix, so `"orders"` matches `analytics.orders`. If two models share
the last part of their name, use the longer name. The same rule applies to the `freshness`
`columns` overrides.

## Anomaly scoring

Every metric series is scored with the `volume_anomaly` rule when it is read. Each point is
compared with the points in the `training_days` before it, and flagged when
`|value - mean| > threshold * stddev` and the change is more than 1% of the mean.

`volume` and `freshness` accept the scoring settings as a dict in place of `True`:

```python
monitors={"volume": {"training_days": 28, "threshold": 4, "spike_failure_percent_threshold": 50}}
```

| Setting | Default |
| --- | --- |
| `training_days` | `14` (weeks with `day_of_week`) |
| `seasonality` | off; `"day_of_week"` compares a point only with the same weekday |
| `min_buckets` | `7` |
| `threshold` | `3` |
| `spike_failure_percent_threshold` | `1`; `None` flags any spike |
| `drop_failure_percent_threshold` | `1`; `None` flags any drop |

Column metrics use the defaults. See the audits' [weekly patterns](audits.md#weekly-patterns) for
when `day_of_week` helps.

**Outages stay flagged.** Without this rule, an outage would become its own history and stop
being flagged within days. Instead, once a point is flagged:

- a row count that stays at 0 stays flagged until rows return;
- a freshness lag that keeps growing (nothing new arrived) stays flagged until the table updates.

These points are shown against the history from before the problem started. Any other change,
such as a table that doubles in size and stays there, becomes the new normal after
`training_days`.

The expected range shown next to a value stays within what the metric can be: never below 0
for counts, lags, and rates, and never above 1 for a null rate.

## When metrics run

Metrics are measured after the plan's or run's own rows are committed, on the package's writer
thread. They are only taken for intervals that succeeded, so an interval stopped by a blocking
audit gets none. A failing or slow metric query loses only that metric and never changes the
SQLMesh result. Re-running or restating an interval replaces its value.

Like audit results, metrics belong to a model version, not an environment. A version built in dev
and then promoted to prod is part of the prod series.
