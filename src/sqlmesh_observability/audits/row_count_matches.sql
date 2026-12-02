/*
  row_count_matches: this model has the same number of rows as another table, within a tolerance.

  Shipped by sqlmesh-observability; copy with `sqlmesh-observe init-audits`. The same check as
  dbt_utils' `equal_rowcount` and dbt_expectations' `expect_table_row_count_to_equal_other_table`.

    audits (row_count_matches(to := raw.orders, to_condition := order_date BETWEEN @start_ds AND @end_ds))

  to                 the table (or model) to compare with
  tolerance_percent  allowed difference, as a percent of the rows in `to` (default 0: exact)
  condition          only count rows of this model where this is true (default TRUE)
  to_condition       only count rows of `to` where this is true (default TRUE)

  Blocking by default, like the dbt tests; add `blocking := false` to only warn. On an incremental
  model only the processed interval of this model is counted, so give `to_condition` the same
  interval (as above) or every run compares one interval with the whole of `to`. Returns one row,
  both counts, when they differ by more than the tolerance.
*/
AUDIT (
  name row_count_matches,
  defaults (
    tolerance_percent = 0,
    condition = TRUE,
    to_condition = TRUE
  )
);

SELECT
  this_side.model_rows,
  other_side.other_rows
FROM (
  SELECT COUNT(*) AS model_rows
  FROM @this_model
  WHERE @condition
) AS this_side
CROSS JOIN (
  SELECT COUNT(*) AS other_rows
  FROM @to
  WHERE @to_condition
) AS other_side
WHERE ABS(this_side.model_rows - other_side.other_rows)
  > CAST(@tolerance_percent AS DOUBLE) / 100.0 * other_side.other_rows
