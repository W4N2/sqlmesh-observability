/*
  relationships: every non-null key in this model exists in another table (referential integrity).

  Shipped by sqlmesh-observability; copy with `sqlmesh-observe init-audits`. The same check as
  dbt's `relationships` test, which SQLMesh has no built-in audit for.

    audits (relationships(column := customer_id, to := analytics.customers, field := id))

  column        the key column in this model
  to            the table (or model) the key must exist in, read in full
  field         the matching column in `to`
  condition     only check rows of this model where this is true (default TRUE)
  to_condition  only accept keys from rows of `to` where this is true (default TRUE)

  Blocking by default, like the dbt test; add `blocking := false` to only warn. For an
  incremental model only the processed interval is checked, so each run reads its new rows and
  the whole of `to`. Rows whose key is NULL pass, as in dbt. Returns each orphan row of this model,
  with its key repeated as `obs_key`.
*/
AUDIT (
  name relationships,
  defaults (
    condition = TRUE,
    to_condition = TRUE
  )
);

WITH child AS (
  SELECT *, @column AS obs_key
  FROM @this_model
  WHERE @column IS NOT NULL AND @condition
), parent AS (
  SELECT DISTINCT @field AS obs_key
  FROM @to
  WHERE @field IS NOT NULL AND @to_condition
)
SELECT child.*
FROM child
LEFT JOIN parent
  ON child.obs_key = parent.obs_key
WHERE parent.obs_key IS NULL
