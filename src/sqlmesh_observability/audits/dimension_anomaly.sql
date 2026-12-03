/*
  dimension_anomaly: flags days where one value of a column has an unusual row count, compared
  with that value's own recent history. Catches one segment (a country, a source, a status)
  vanishing or spiking while the table's total looks normal.

  Shipped by sqlmesh-observability; copy with `sqlmesh-observe init-audits`, which also copies the
  macros it uses (macros/observability_audits.py). Like Elementary's `dimension_anomalies`.

    audits (dimension_anomaly(dimension := country, time_column := ds, source := analytics.orders))

  dimension       column (or expression) whose values are scored separately; NULL is its own value
  time_column     column whose date defines the daily bucket
  source          the audited model itself, as for volume_anomaly
  max_dimensions  score only this many values: those with the most rows in the window (default 100)
  min_rows        skip values averaging fewer rows a day than this over the training days
                  (default 0). Rare values swing by large factors from one day to the next, so a
                  value with a handful of rows a day is flagged often; set this to ignore them.
  training_days, seasonality, min_buckets, threshold, spike_failure_percent_threshold,
  drop_failure_percent_threshold
                  as for volume_anomaly, applied to each value's own daily counts

  A day with no rows for a value counts as 0, so a value that disappears is caught. A new value is
  scored against zeros and is flagged on its first day. Returns one row per flagged value and day
  in the processed interval.
*/
AUDIT (
  name dimension_anomaly,
  blocking false,
  defaults (
    max_dimensions = 100,
    min_rows = 0,
    training_days = 14,
    seasonality = NULL,
    min_buckets = 7,
    threshold = 3,
    spike_failure_percent_threshold = 1,
    drop_failure_percent_threshold = 1
  )
);

WITH spine AS (
  SELECT bucket, slot
  FROM (@obs_day_spine(@start_ds, @end_ds, @training_days, @seasonality)) AS days
), history AS (
  SELECT MIN(CAST(@time_column AS DATE)) AS first_bucket
  FROM @source
), counts AS (
  SELECT
    CAST(@time_column AS DATE) AS bucket,
    COALESCE(CAST(@dimension AS VARCHAR), '(null)') AS dimension_value,
    COUNT(*) AS row_count
  FROM @source
  WHERE CAST(@time_column AS DATE) BETWEEN @obs_training_start(@start_ds, @training_days, @seasonality)
    AND CAST(@end_ds AS DATE)
  GROUP BY CAST(@time_column AS DATE), COALESCE(CAST(@dimension AS VARCHAR), '(null)')
), ranked AS (
  SELECT
    dimension_value,
    ROW_NUMBER() OVER (ORDER BY SUM(row_count) DESC, dimension_value) AS dimension_rank
  FROM counts
  GROUP BY dimension_value
), dimensions AS (
  SELECT dimension_value
  FROM ranked
  WHERE dimension_rank <= @max_dimensions
), series AS (
  SELECT
    spine.bucket,
    spine.slot,
    dimensions.dimension_value,
    COALESCE(counts.row_count, 0) AS row_count
  FROM spine
  CROSS JOIN dimensions
  LEFT JOIN counts
    ON spine.bucket = counts.bucket AND dimensions.dimension_value = counts.dimension_value
), training AS (
  SELECT
    series.dimension_value,
    series.slot,
    COUNT(*) AS training_buckets,
    AVG(series.row_count) AS mean_row_count,
    COALESCE(STDDEV_SAMP(series.row_count), 0) AS stddev_row_count
  FROM series
  CROSS JOIN history
  WHERE series.bucket < CAST(@start_ds AS DATE)
    AND series.bucket >= history.first_bucket
  GROUP BY series.dimension_value, series.slot
)
SELECT
  series.bucket,
  series.dimension_value,
  series.row_count,
  training.mean_row_count,
  training.stddev_row_count,
  (series.row_count - training.mean_row_count) / NULLIF(training.stddev_row_count, 0) AS z_score,
  training.training_buckets
FROM series
INNER JOIN training
  ON series.dimension_value = training.dimension_value AND series.slot = training.slot
WHERE series.bucket >= CAST(@start_ds AS DATE)
  AND training.training_buckets >= @min_buckets
  AND training.mean_row_count >= @min_rows
  AND ABS(series.row_count - training.mean_row_count) > @threshold * training.stddev_row_count
  AND (
    (
      series.row_count >= training.mean_row_count
      AND (
        @spike_failure_percent_threshold IS NULL
        OR series.row_count > (1 + CAST(@spike_failure_percent_threshold AS DOUBLE) / 100.0) * training.mean_row_count
      )
    )
    OR (
      series.row_count < training.mean_row_count
      AND (
        @drop_failure_percent_threshold IS NULL
        OR series.row_count < (1 - CAST(@drop_failure_percent_threshold AS DOUBLE) / 100.0) * training.mean_row_count
      )
    )
  )
