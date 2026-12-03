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

| Audit | Catches | Blocking by default |
| --- | --- | --- |
| [`volume_anomaly`](#volume_anomaly) | A day with too many or too few rows, or none | no |
| [`freshness_anomaly`](#freshness_anomaly) | Newest data older than a fixed limit | no |
| [`column_anomaly`](#column_anomaly) | A day whose null rate or average of one column is unusual | no |
| [`dimension_anomaly`](#dimension_anomaly) | One value of a column (a country, a source) vanishing or spiking | no |
| [`relationships`](#relationships) | Keys with no match in another table | yes |
| [`row_count_matches`](#row_count_matches) | Rows lost or duplicated compared with another table | yes |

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

## How the anomaly audits decide

`volume_anomaly`, `column_anomaly`, and `dimension_anomaly` use the same rule. For each day in
the interval SQLMesh is processing, they:

1. Bucket the model's rows into days by `time_column`.
2. Take the `training_days` days before the processed interval as history. Days before the
   table's first row are left out, and a day with no rows counts as 0.
3. Compute the history's mean and sample standard deviation.
4. Flag the day if it is more than `threshold` standard deviations from the mean, and more than
   1% away from it.

Nothing is flagged until there are `min_buckets` days of history.

Take an `orders` model that received between 401 and 438 orders a day over the last two weeks:

| | |
| --- | --- |
| History (14 days) | 413, 418, 425, 410, 434, 438, 401, 424, 412, 409, 403, 423, 424, 429 |
| Mean | 418.8 |
| Standard deviation | 11.2 |
| Normal range (mean ± 3 × 11.2) | 385 to 452 |

A day with 415 orders passes. A day with 360, or 470, fails. So the range adapts to each table: a
table that varies a lot day to day gets a wide range, and a steady one gets a narrow range.

### What a failure looks like

Say that on 2024-01-16 orders from Germany stopped arriving, and more orders came in without a
discount code. The day's total, 415, looked normal. With these audits on the model:

```sql
audits (
  volume_anomaly(time_column := order_date, source := analytics.orders),
  dimension_anomaly(dimension := country, time_column := order_date, source := analytics.orders),
  column_anomaly(column := discount_code, metric := null_rate, time_column := order_date,
                 source := analytics.orders)
)
```

SQLMesh reports each non-blocking failure as a warning and carries on:

```text
[WARNING] analytics.orders: 'dimension_anomaly' audit error: 3 rows failed. Learn more in logs: ...
[WARNING] analytics.orders: 'column_anomaly' audit error: 1 row failed. Learn more in logs: ...
[1/1] analytics.orders   [insert 2024-01-16 - 2024-01-16, audits passed 1 failed 2]   0.08s
```

Each anomaly audit returns one row per flagged day, with the numbers behind the decision.
`dimension_anomaly` returned one row per country:

| bucket | dimension_value | row_count | mean_row_count | stddev_row_count | z_score |
| --- | --- | ---: | ---: | ---: | ---: |
| 2024-01-16 | DE | 0 | 125.1 | 3.4 | -36.6 |
| 2024-01-16 | FR | 123 | 83.0 | 2.0 | 20.0 |
| 2024-01-16 | US | 292 | 210.6 | 5.9 | 13.7 |

Germany dropped to 0, and its orders seem to have been counted as the US and France instead.
`column_anomaly` returned the null rate of `discount_code`: 0.50 against a usual 0.20.
`volume_anomaly` passed, because 415 is inside 385 to 452. That is why `dimension_anomaly` exists.

With `sample_rows` set in `install()`, the package keeps these rows. `sqlmesh-observe status`
lists the open issues:

```text
Open issues  2
   Model                Issue                                                          Intervals   Kind          Detail
⚠  db.analytics.orders  column_anomaly(column := discount_code, metric := null_rate, …)  2024-01-16  non-blocking  1 row
⚠  db.analytics.orders  dimension_anomaly(dimension := country, …)                       2024-01-16  non-blocking  3 rows
```

The [report](report.md) shows the same rows on the model's page. The issue stays open until a
later run checks the audit again and it passes.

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

Examples:

```sql
-- The defaults: the last 14 days, 3 standard deviations.
volume_anomaly(time_column := order_date, source := analytics.orders)

-- Stop the plan when it fails, for a table that downstream reports depend on.
volume_anomaly(time_column := order_date, source := analytics.orders, blocking := true)

-- Only care about drops: ignore any spike under 100% (double the usual count).
volume_anomaly(time_column := order_date, source := analytics.orders,
               spike_failure_percent_threshold := 100)

-- Quiet weekends: compare each day with the same weekday over the last 14 weeks.
volume_anomaly(time_column := order_date, source := analytics.orders,
               seasonality := 'day_of_week')

-- A noisy table: a month of history and a wider band.
volume_anomaly(time_column := event_ts, source := analytics.events,
               training_days := 28, threshold := 4)
```

## `freshness_anomaly`

Fails when the newest `time_column` value is older than the end of the processed interval (no
later than the execution time) minus `warn_after_hours`, or when the model is empty.

| Argument | Default | Meaning |
| --- | --- | --- |
| `time_column` | required | Timestamp column to check. |
| `source` | required | The audited model. |
| `warn_after_hours` | `24` | Allowed age of the newest row. |

Unlike the other three, it uses a fixed limit rather than history, so it keeps failing for as
long as no new data arrives. During a backfill each batch is judged against its own interval, so
loading old history does not fail. A failure returns the newest value found and the cutoff it was
compared with.

Examples:

```sql
-- Loaded daily, and a day late is acceptable.
freshness_anomaly(time_column := loaded_at, source := analytics.orders, warn_after_hours := 36)

-- Loaded hourly: fail after three hours without new rows, and stop the plan.
freshness_anomaly(time_column := event_ts, source := analytics.clicks, warn_after_hours := 3,
                  blocking := true)

-- A full-refresh model: the newest updated_at in the whole table, against the execution time.
freshness_anomaly(time_column := updated_at, source := analytics.customers)
```

To have the lag scored against its own history instead of a fixed limit, use the
[freshness monitor](monitors.md#freshness).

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

Examples:

```sql
-- An upstream change starts dropping emails.
column_anomaly(column := email, metric := null_rate, time_column := signup_date,
               source := analytics.users)

-- Prices suddenly in cents instead of dollars: the average jumps a hundredfold.
column_anomaly(column := amount, metric := mean, time_column := order_date,
               source := analytics.orders)

-- One audit per column: list it once for each.
column_anomaly(column := shipped_at, metric := null_rate, time_column := order_date,
               source := analytics.orders),
column_anomaly(column := quantity, metric := mean, time_column := order_date,
               source := analytics.orders)
```

`null_rate` on a column that is never null has a flat history of zeros, so the first null fails.
That is usually what you want for a required column. If it is not, use SQLMesh's
`not_null_proportion` with a fixed limit instead.

## `dimension_anomaly`

Flags a day where one value of a column, such as a country or a source system, has an unusual
row count compared with that value's own history. It catches one segment vanishing while the
table's total looks normal, which `volume_anomaly` cannot see. See
[What a failure looks like](#what-a-failure-looks-like) for an example.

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
With `min_rows := 100` it failed on none. By NYC 311 borough, it failed on 46 of 435 days, and
still on 33 with `min_rows := 100`: each of the five boroughs has unusual days of its own. Use it
on a column with a few large values, or raise `threshold`.

Examples:

```sql
-- One source system stops sending while the others carry on.
dimension_anomaly(dimension := source_system, time_column := loaded_at,
                  source := analytics.events)

-- An expression: group unknown countries together rather than scoring NULL on its own.
dimension_anomaly(dimension := COALESCE(country, 'unknown'), time_column := order_date,
                  source := analytics.orders)

-- Many small values: score only the 20 largest, and skip any under 50 rows a day.
dimension_anomaly(dimension := store_id, time_column := order_date, source := analytics.orders,
                  max_dimensions := 20, min_rows := 50)
```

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

When `to` is another SQLMesh model, add it to this model's `depends_on`:

```sql
MODEL (
  name analytics.orders,
  depends_on (analytics.customers),
  audits (relationships(column := customer_id, to := analytics.customers, field := id))
);
```

SQLMesh then builds `analytics.customers` first, and the audit reads the version of it that the
same plan built. Without `depends_on`, nothing makes SQLMesh build it first, so on the first plan
the audit fails because the table does not exist yet.

It is blocking by default, like the dbt test. Add `blocking := false` to only warn. Rows whose key
is NULL pass; add `not_null(columns := (customer_id))` to require a key. On an incremental model
only the processed interval is checked, but `to` is read in full on every run, so point it at a
table whose size you are happy to scan that often.

Examples:

```sql
-- Orders may not point at a deleted customer.
relationships(column := customer_id, to := analytics.customers, field := id,
              to_condition := deleted_at IS NULL)

-- Skip test orders, and only warn.
relationships(column := customer_id, to := analytics.customers, field := id,
              condition := NOT is_test, blocking := false)

-- Every order line belongs to an order, and the key is required.
not_null(columns := (order_id)),
relationships(column := order_id, to := analytics.orders, field := order_id)
```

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

As with `relationships`, when `to` is another SQLMesh model, add it to this model's
`depends_on`.

It is blocking by default; add `blocking := false` to only warn. On an incremental model only
the processed interval of this model is counted, so give `to_condition` the same interval, as in
the example. Otherwise each run compares one interval with the whole of `to`. A failure returns
both counts.

Examples:

```sql
-- A full-refresh copy must have exactly as many rows as its source.
row_count_matches(to := raw.customers)

-- A model that drops duplicates: up to 2% fewer rows than the raw interval is fine.
row_count_matches(to := raw.events, to_condition := event_date BETWEEN @start_ds AND @end_ds,
                  tolerance_percent := 2)

-- Compare only what this model keeps: raw rows that are not test orders.
row_count_matches(to := raw.orders,
                  to_condition := order_date BETWEEN @start_ds AND @end_ds AND NOT is_test)
```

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

## Choosing settings

Start with the defaults, which suit most daily tables. Then adjust based on what you see:

| What you see | Change |
| --- | --- |
| Flagged on ordinary weekends, or misses weekday drops | `seasonality := 'day_of_week'` |
| Flagged on holidays and other real but harmless days | `threshold := 4`, or more `training_days` |
| Small spikes you don't care about | `spike_failure_percent_threshold := 50` |
| Small drops you don't care about | `drop_failure_percent_threshold := 20` |
| `dimension_anomaly` fires on rare values | `min_rows := 50`, or `max_dimensions := 20` |
| A new table flags nothing yet | Expected: it needs `min_buckets` (7) days of history |
| A failure must stop the deploy | `blocking := true` |

On real data, expect the defaults to flag up to about one day a month on a busy table, mostly on
days that really are unusual, such as holidays. In a 14-month replay of NYC 311 requests,
`volume_anomaly` flagged 13 of 435 days, including July 4th (40% above normal) and Veterans Day
(20% below).

## A complete example

An incremental fact table with checks on the shape of each day, its keys, and its load:

```sql
MODEL (
  name analytics.orders,
  kind INCREMENTAL_BY_TIME_RANGE (time_column order_date),
  cron '@daily',
  grain order_id,
  depends_on (analytics.customers),  -- for the relationships audit
  audits (
    -- Keys: blocking, because downstream joins depend on them.
    not_null(columns := (order_id, customer_id)),
    unique_values(columns := (order_id)),
    relationships(column := customer_id, to := analytics.customers, field := id),
    row_count_matches(to := raw.orders,
                      to_condition := order_date BETWEEN @start_ds AND @end_ds),

    -- Shape of each day: warnings, compared with the same weekday.
    volume_anomaly(time_column := order_date, source := analytics.orders,
                   seasonality := 'day_of_week'),
    dimension_anomaly(dimension := country, time_column := order_date,
                      source := analytics.orders, min_rows := 50),
    column_anomaly(column := amount, metric := mean, time_column := order_date,
                   source := analytics.orders),

    -- Arrival: keeps failing until new data lands.
    freshness_anomaly(time_column := loaded_at, source := analytics.orders,
                      warn_after_hours := 36)
  )
);
```

## Things to know

- **Flat history.** If every history day has the same value, the standard deviation is 0 and any
  change would be flagged. Changes under 1% of the mean are ignored by default, so a table of 200
  rows that gains one is not flagged. To ignore larger changes, raise
  `spike_failure_percent_threshold` and/or `drop_failure_percent_threshold`. For example,
  `spike_failure_percent_threshold := 50` flags a high day only if it is more than 50% above the
  mean. Set them to `NULL` to flag any change, as Elementary does by default.
- **Audits or monitors.** The audits run inside the plan or run and can block it. The
  [passive monitors](monitors.md) measure every model with no per-model setup, never block, and
  score at read time. Use audits where a failure should be seen at deploy time, and monitors for
  broad coverage.
- **Time zones.** Days are bucketed in the warehouse session's time zone. Freshness compares
  timezone-naive timestamps with SQLMesh's execution time, which is UTC.
- **Long backfills.** One batch can cover at most 10,000 days. Set the model's `batch_size` for
  longer backfills.
- **Dev previews.** On dev preview tables built without cloning, SQLMesh makes all audits
  non-blocking, because the table holds only part of the data.
- **Portability.** The audits are written so SQLMesh can transpile them for DuckDB, Snowflake,
  and BigQuery, and run in the live tests on Postgres, MotherDuck, Snowflake, and BigQuery.
