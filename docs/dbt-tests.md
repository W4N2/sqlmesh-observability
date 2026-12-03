# Coming from dbt

Most tests from dbt, dbt_utils, and dbt_expectations already exist as SQLMesh built-in audits,
under different names. This page maps each one to its SQLMesh audit, or to this package's audit
or monitor where SQLMesh has none.

Audits are attached in the model's `MODEL` block:

```sql
MODEL (
  name analytics.orders,
  depends_on (analytics.customers),  -- relationships reads it; see the Audits page
  audits (
    not_null(columns := (order_id, customer_id)),
    unique_values(columns := (order_id)),
    accepted_values(column := status, is_in := ('placed', 'shipped', 'returned')),
    relationships(column := customer_id, to := analytics.customers, field := id)
  )
);
```

Some differences from dbt:

- **Blocking.** A failing SQLMesh audit stops the plan by default, like a dbt test with
  `severity: error`. For a warning, use the `_non_blocking` version of a built-in
  (`not_null_non_blocking`) or add `blocking := false`.
- **Filters.** Built-in audits take `condition := <expression>`, like a dbt test's `where`.
- **Incremental models.** An audit checks only the interval being processed, not the whole
  table.

✅ SQLMesh built-in · 📦 this package (`sqlmesh-observe init-audits`) · 🔭 a passive monitor in
this package · ⬜ no equivalent yet

## dbt

| dbt test | Use | |
| --- | --- | :-: |
| `not_null` | `not_null(columns := (col))` | ✅ |
| `unique` | `unique_values(columns := (col))` | ✅ |
| `accepted_values` | `accepted_values(column := col, is_in := ('a', 'b'))` | ✅ |
| `relationships` | [`relationships(column := col, to := other.model, field := id)`](audits.md#relationships) | 📦 |

## dbt_utils

| dbt_utils test | Use | |
| --- | --- | :-: |
| `expression_is_true` | `forall(criteria := (amount >= 0, status IS NOT NULL))` | ✅ |
| `unique_combination_of_columns` | `unique_combination_of_columns(columns := (a, b))` | ✅ |
| `accepted_range` | `accepted_range(column := col, min_v := 0, max_v := 100)` | ✅ |
| `not_accepted_values` | `not_accepted_values(column := col, is_in := ('x'))` | ✅ |
| `at_least_one` | `at_least_one(column := col)` | ✅ |
| `not_constant` | `not_constant(column := col)` | ✅ |
| `not_empty_string` | `not_empty_string(column := col)` | ✅ |
| `not_null_proportion` | `not_null_proportion(column := col, threshold := 0.95)` | ✅ |
| `sequential_values` | `sequential_values(column := col, interval := 1)` | ✅ |
| `mutually_exclusive_ranges` | `mutually_exclusive_ranges(lower_bound_column := starts, upper_bound_column := ends)` | ✅ |
| `relationships_where` | [`relationships(..., condition := ..., to_condition := ...)`](audits.md#relationships) | 📦 |
| `recency` | [`freshness_anomaly(time_column := updated_at, source := this.model, warn_after_hours := 24)`](audits.md#freshness_anomaly) | 📦 |
| `equal_rowcount` | [`row_count_matches(to := other.model)`](audits.md#row_count_matches) | 📦 |
| `fewer_rows_than` | | ⬜ |
| `equality`, `cardinality_equality` | | ⬜ |

## dbt_expectations

| dbt_expectations test | Use | |
| --- | --- | :-: |
| `expect_column_values_to_be_between` | `accepted_range(column := col, min_v := 0, max_v := 100)` | ✅ |
| `expect_column_values_to_match_regex_list` | `match_regex_pattern_list(column := col, patterns := ('^A', '^B'))` | ✅ |
| `expect_column_values_to_not_match_regex_list` | `not_match_regex_pattern_list(column := col, patterns := (...))` | ✅ |
| `expect_column_values_to_match_like_pattern_list` | `match_like_pattern_list(column := col, patterns := ('A%'))` | ✅ |
| `expect_column_values_to_not_match_like_pattern_list` | `not_match_like_pattern_list(column := col, patterns := (...))` | ✅ |
| `expect_column_value_lengths_to_be_between` | `string_length_between(column := col, min_v := 2, max_v := 10)` | ✅ |
| `expect_column_value_lengths_to_equal` | `string_length_equal(column := col, v := 2)` | ✅ |
| `expect_column_mean_to_be_between` | `mean_in_range(column := col, min_v := 0, max_v := 10)` | ✅ |
| `expect_column_stdev_to_be_between` | `stddev_in_range(column := col, min_v := 0, max_v := 5)` | ✅ |
| `expect_table_row_count_to_be_between` (minimum only) | `number_of_rows(threshold := 99)`: fails unless there are more than 99 rows | ✅ |
| `expect_column_values_to_be_within_n_stdevs` | `z_score(column := col, threshold := 3)` | ✅ |
| `expect_row_values_to_have_recent_data` | [`freshness_anomaly(...)`](audits.md#freshness_anomaly) | 📦 |
| `expect_table_row_count_to_equal_other_table` | [`row_count_matches(to := other.model)`](audits.md#row_count_matches) | 📦 |

SQLMesh also has `valid_email`, `valid_url`, `valid_uuid`, `valid_http_method`, `kl_divergence`,
and `chi_square`. See SQLMesh's
[audits documentation](https://sqlmesh.readthedocs.io/en/stable/concepts/audits/#built-in-audits)
for every built-in and its arguments.

## Elementary

| Elementary test | Use | |
| --- | --- | :-: |
| `volume_anomalies` | [`volume_anomaly(time_column := ds, source := this.model)`](audits.md#volume_anomaly) | 📦 |
| `freshness_anomalies`, `event_freshness_anomalies` | [`freshness_anomaly`](audits.md#freshness_anomaly) with a fixed limit, or the [freshness monitor](monitors.md), which scores the lag against its history | 📦 🔭 |
| `column_anomalies` (`null_count`, `average`) | [`column_anomaly(column := col, metric := null_rate)`](audits.md#column_anomaly) or `metric := mean` | 📦 |
| `all_columns_anomalies` | The [column monitors](monitors.md), one entry per column | 🔭 |
| `schema_changes` | The [schema monitor](monitors.md), which records added, removed, and retyped columns | 🔭 |
| `dimension_anomalies` | [`dimension_anomaly(dimension := country, time_column := ds, source := this.model)`](audits.md#dimension_anomaly) | 📦 |

Audits run during plans and runs, and a blocking one stops a bad deploy. Monitors only record and
score after the fact, and show up in the [report](report.md), [alerts](alerts.md), and the
[plan and run summary](cli.md#during-sqlmesh-plan-and-sqlmesh-run).

## Writing your own

Anything else can be a SQL file in your project's `audits/` directory. An audit is a query that
returns the bad rows:

```sql
AUDIT (name positive_amounts);
SELECT * FROM @this_model WHERE amount <= 0
```

See SQLMesh's [audits documentation](https://sqlmesh.readthedocs.io/en/stable/concepts/audits/).
