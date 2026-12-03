/*
  volume_anomaly: flags days whose row count deviates from recent history.

  Shipped by sqlmesh-observability; copy with `sqlmesh-observe init-audits`, which also copies the
  macros it uses (macros/observability_audits.py).

    audits (volume_anomaly(time_column := ds, source := analytics.orders))

  time_column    column whose date defines the daily bucket
  source         the audited model itself. A named model resolves to the same version's physical
                 table, unfiltered; @this_model would only contain the processed interval.
  training_days  days before the processed interval used as history (default 14)
  seasonality    NULL (default): compare with every day of history. day_of_week: compare a day
                 only with the same weekday, over the training_days weeks before it (so 14 means
                 14 weeks). For tables with a weekly pattern, such as quieter weekends.
  min_buckets    minimum days of real history, counted from the first day present in source;
                 with fewer, nothing is flagged (default 7). With day_of_week, weeks of history.
  threshold      flag when |count - mean| > threshold * sample stddev (default 3)
  spike_failure_percent_threshold
                 ignore spikes smaller than this percent of the training mean: a day above the
                 mean is flagged only if count > (1 + pct / 100) * mean (default 1)
  drop_failure_percent_threshold
                 ignore drops smaller than this percent: a day below the mean is flagged only if
                 count < (1 - pct / 100) * mean (default 1)
                 These two match Elementary's ignore_small_changes. Each applies only in its own
                 direction. The default of 1 keeps a table that rarely changes size from being
                 flagged on every small change; set NULL to flag any change.

  A day with no rows counts as 0. It is also flagged, whatever the statistics say, when every day
  of history before the current run of empty days had rows, and at least min_buckets of them are
  in the window: a source that stops keeps failing for about training_days - min_buckets days
  instead of becoming its own history. Use freshness_anomaly with warn_after_hours for an alert
  that lasts until data returns.

  Returns one row per flagged day in the processed interval. No dialect is set: the query parses in
  the project's dialect, and all date arithmetic is done by the macros at render time, so the SQL
  is portable.
*/
AUDIT (
  name volume_anomaly,
  blocking false,
  defaults (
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
  SELECT CAST(@time_column AS DATE) AS bucket, COUNT(*) AS row_count
  FROM @source
  WHERE CAST(@time_column AS DATE) BETWEEN @obs_training_start(@start_ds, @training_days, @seasonality)
    AND CAST(@end_ds AS DATE)
  GROUP BY CAST(@time_column AS DATE)
), series AS (
  SELECT spine.bucket, spine.slot, COALESCE(counts.row_count, 0) AS row_count
  FROM spine
  LEFT JOIN counts
    ON spine.bucket = counts.bucket
), past AS (
  SELECT series.bucket, series.slot, series.row_count
  FROM series
  CROSS JOIN history
  WHERE series.bucket < CAST(@start_ds AS DATE)
    AND series.bucket >= history.first_bucket
), training AS (
  SELECT
    past.slot,
    COUNT(*) AS training_buckets,
    AVG(past.row_count) AS mean_row_count,
    COALESCE(STDDEV_SAMP(past.row_count), 0) AS stddev_row_count
  FROM past
  GROUP BY past.slot
), last_rows AS (
  SELECT MAX(past.bucket) AS last_bucket
  FROM past
  WHERE past.row_count > 0
), before_gap AS (
  SELECT
    past.slot,
    COUNT(*) AS days,
    SUM(CASE WHEN past.row_count > 0 THEN 1 ELSE 0 END) AS days_with_rows
  FROM past
  CROSS JOIN last_rows
  WHERE past.bucket <= last_rows.last_bucket
  GROUP BY past.slot
)
SELECT
  series.bucket,
  series.row_count,
  training.mean_row_count,
  training.stddev_row_count,
  (series.row_count - training.mean_row_count) / NULLIF(training.stddev_row_count, 0) AS z_score,
  training.training_buckets
FROM series
INNER JOIN training
  ON series.slot = training.slot
LEFT JOIN before_gap
  ON series.slot = before_gap.slot
WHERE series.bucket >= CAST(@start_ds AS DATE)
  AND training.training_buckets >= @min_buckets
  AND (
    (
      series.row_count = 0
      AND before_gap.days >= @min_buckets
      AND before_gap.days_with_rows = before_gap.days
    )
    OR (
      ABS(series.row_count - training.mean_row_count) > @threshold * training.stddev_row_count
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
    )
  )
