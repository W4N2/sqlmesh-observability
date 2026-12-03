# Audits

The package ships six SQLMesh audits. Four work like Elementary's `volume_anomalies`,
`freshness_anomalies`, `column_anomalies`, and `dimension_anomalies` tests. [`relationships`](#relationships) and
[`row_count_matches`](#row_count_matches) work like dbt's `relationships` and dbt_utils'
`equal_rowcount`, which SQLMesh has no built-ins for. They are ordinary SQLMesh
audits, so they run on every plan and run, and a blocking one stops a plan before promotion.

SQLMesh's own built-in audits cover most other dbt tests. [Coming from dbt](dbt-tests.md) maps
each one to its SQLMesh name.

Each anomaly audit computes its history from the model's own table when it runs. It needs no
stored metrics and works the first time it runs, as long as the table already has enough history.

## Adding them to a project

```bash
sqlmesh-observe init-audits
```

This writes `audits/volume_anomaly.sql`, `audits/freshness_anomaly.sql`,
`audits/column_anomaly.sql`, `audits/dimension_anomaly.sql`, `audits/relationships.sql`,
`audits/row_count_matches.sql`, and `macros/observability_audits.py`. Then attach the audits per
model:

```sql
MODEL (
  name analytics.orders,
  kind INCREMENTAL_BY_TIME_RANGE (time_column order_date),
  audits (
    volume_anomaly(time_column := order_date, source := analytics.orders),
    freshness_anomaly(time_column := updated_at, source := analytics.orders, warn_after_hours := 24),
    column_anomaly(column := status, metric := null_rate, time_column := order_date,
                   source := analytics.orders)
  )
);
```

`source` must name the audited model itself. A named model resolves to the same version's
table with its full history, while `@this_model` would only see the interval being processed.

The four anomaly audits are non-blocking by default. Add `blocking := true` to make a failure
stop the plan.

## `volume_anomaly`

Flags a day in the processed interval whose row count is unusual compared with the days before it.

| Argument | Default | Meaning |
| --- | --- | --- |
| `time_column` | required | Column whose date (`CAST(... AS DATE)`) buckets rows into days. |
| `source` | required | The audited model. |
| `training_days` | `14` | Days before each checked day used as history. With `day_of_week`, weeks. |
| `seasonality` | off | `day_of_week` compares a day only with the same weekday in the `training_days` weeks before it. See [Weekly patterns](#weekly-patterns). |
| `min_buckets` | `7` | Fewest history days needed. With fewer, nothing is flagged. With `day_of_week`, weeks. |
| `threshold` | `3` | How many sample standard deviations from the history mean count as unusual. |
| `spike_failure_percent_threshold` | `1` | Flag a day above the mean only if it is also more than this percent above it. `NULL` flags any spike. |
| `drop_failure_percent_threshold` | `1` | Flag a day below the mean only if it is also more than this percent below it. `NULL` flags any drop. |

Days with no rows count as 0, so a missing day is caught. If the source stops, the empty days
would soon become the history they are compared with, and the audit would go quiet. So a day with
no rows is also flagged whenever every history day before the gap had rows and at least
`min_buckets` of them are still in the window: with the defaults, for the first 8 days of an
outage. For an alert that lasts until data returns, add `freshness_anomaly`.

## `freshness_anomaly`

Fails when the newest `time_column` value is older than the end of the processed interval (no
later than the execution time) minus `warn_after_hours`, or when the model is empty.

| Argument | Default | Meaning |
| --- | --- | --- |
| `time_column` | required | Timestamp column to check. |
| `source` | required | The audited model. |
| `warn_after_hours` | `24` | Allowed age of the newest row. |

## `column_anomaly`

Flags a day whose null rate or average for one column is unusual compared with the days before
it. It takes every `volume_anomaly` argument, plus:

| Argument | Meaning |
| --- | --- |
| `column` | The column to measure. |
| `metric` | `null_rate` (share of rows where the column is null, 0 to 1) or `mean` (average of the non-null values). |

A day with no value is neither flagged nor used as history. That covers a day with no rows, and
a `mean` day where every value is null. Missing data is `volume_anomaly`'s job. An unknown
`metric` is an audit error, and SQLMesh fails the plan on any audit error, even for a
non-blocking audit.

## `dimension_anomaly`

Flags a day where one value of a column, such as a country or a source system, has an unusual
row count compared with that value's own history. It catches one segment vanishing while the
table's total looks normal, which `volume_anomaly` cannot see.

```sql
audits (
  dimension_anomaly(dimension := country, time_column := order_date, source := analytics.orders)
)
```

It takes every `volume_anomaly` argument, applied to each value's daily counts, plus:

| Argument | Default | Meaning |
| --- | --- | --- |
| `dimension` | required | The column, or an expression, whose values are scored separately. NULL counts as its own value. |
| `max_dimensions` | `100` | Score only this many values: the ones with the most rows over the training window and the processed interval. |
| `min_rows` | `0` | Skip values averaging fewer rows a day than this over the history. |

A day with no rows for a value counts as 0, so a value that disappears is caught. A value seen
for the first time is scored against zeros, so it is flagged on its first day. Each flagged row
names the day, the value, and its count.

Each value is scored on its own, and the audit fails if any of them is flagged, so it fires more
often than `volume_anomaly` on the same table: roughly once per value for each time
`volume_anomaly` would fire. Values with only a few rows a day are the noisiest, since going from
2 rows to 7 is far outside their history. Set `min_rows` to leave those out.

In a replay of real data (`scripts/replay.py`), by Hacker News item type, the audit failed on 26
of 319 days before the source stopped, all from polls and job posts averaging under 4 rows a day.
With `min_rows := 100` it failed on none. By NYC 311 borough, it failed on 46 of 435 days, and still on 33 with
`min_rows := 100`: each of the five boroughs has unusual days of its own. Use it on a column
with a few large values, or raise `threshold`.

## `relationships`

Fails when a non-null key in this model has no match in another table, the same check as dbt's
`relationships` test. It returns the orphan rows, so `sample_rows` in `install()` keeps a few of
them for the report.

```sql
audits (
  relationships(column := customer_id, to := analytics.customers, field := id)
)
```

| Argument | Default | Meaning |
| --- | --- | --- |
| `column` | required | The key column in this model. |
| `to` | required | The table or model the key must exist in. |
| `field` | required | The matching column in `to`. |
| `condition` | `TRUE` | Only check this model's rows where this is true, e.g. `condition := status <> 'test'`. |
| `to_condition` | `TRUE` | Only accept keys from rows of `to` where this is true, e.g. `to_condition := is_active`. |

It is blocking by default, like the dbt test. Add `blocking := false` to only warn. Rows whose key
is NULL pass; add `not_null(columns := (customer_id))` to require a key. On an incremental model
only the processed interval is checked, but `to` is read in full on every run, so point it at a
table whose size you are happy to scan that often.

## `row_count_matches`

Fails when this model's row count differs from another table's by more than a tolerance, like
dbt_utils' `equal_rowcount`. Use it to catch rows lost or duplicated between a source and a model
built from it.

```sql
audits (
  row_count_matches(
    to := raw.orders,
    to_condition := order_date BETWEEN @start_ds AND @end_ds
  )
)
```

| Argument | Default | Meaning |
| --- | --- | --- |
| `to` | required | The table or model to compare with. |
| `tolerance_percent` | `0` | Allowed difference, as a percent of the rows in `to`. `0` means the counts must be equal. |
| `condition` | `TRUE` | Only count this model's rows where this is true. |
| `to_condition` | `TRUE` | Only count rows of `to` where this is true. |

It is blocking by default; add `blocking := false` to only warn. On an incremental model only
the processed interval of this model is counted, so give `to_condition` the same interval, as in
the example. Otherwise each run compares one interval with the whole of `to`. A failure returns
both counts.

## Weekly patterns

Many tables are quieter at weekends. With the default history of the last 14 days, weekends and
weekdays are averaged together, so the standard deviation is wide. Weekends are then never
flagged, but neither is a weekday that drops by a third.

`seasonality := day_of_week` compares Monday with earlier Mondays only:

```sql
audits (
  volume_anomaly(time_column := ds, source := analytics.orders, seasonality := 'day_of_week')
)
```

`training_days` then counts weeks (14 weeks of Mondays by default), and `min_buckets` counts
weeks too, so the audit flags nothing for its first 7 weeks. It works for `volume_anomaly`,
`column_anomaly`, and `dimension_anomaly`.

Measured on real data by removing part of one day's rows and checking whether the audit noticed
(`scripts/replay.py` has the data):

| Data | Weekends vs weekdays | Rule | A 30% drop caught | A 50% drop caught | False alarms |
| --- | --- | --- | --- | --- | --- |
| Hacker News items | 27% lower | default | 14% of days | 62% | none in 214 days |
| | | `day_of_week` | 82% | 100% | 5 in 214 days |
| NYC 311 requests | 12% lower | default | 37% | 91% | 11 in 330 days |
| | | `day_of_week` | 41% | 88% | 11 in 330 days |

It pays off when the weekly pattern is strong, and makes little difference when it is weak.

## Things to know

- **Flat history.** If every history day has the same value, the standard deviation is 0 and any
  change would be flagged. Changes under 1% of the mean are ignored by default, so a table of 200
  rows that gains one is not flagged. To ignore larger changes, raise
  `spike_failure_percent_threshold` and/or `drop_failure_percent_threshold`. For example,
  `spike_failure_percent_threshold := 50` flags a high day only if it is more than 50% above the
  mean. Set them to `NULL` to flag any change, as Elementary does by default.
- **Time zones.** Days are bucketed in the warehouse session's time zone. Freshness compares
  timezone-naive timestamps with SQLMesh's execution time, which is UTC.
- **Long backfills.** One batch can cover at most 10,000 days. Set the model's `batch_size` for
  longer backfills.
- **Dev previews.** On dev preview tables built without cloning, SQLMesh makes all audits
  non-blocking, because the table holds only part of the data.
- **Portability.** The audits are written so SQLMesh can transpile them for DuckDB, Snowflake,
  and BigQuery, and run in the live tests on Postgres, MotherDuck, Snowflake, and BigQuery.
