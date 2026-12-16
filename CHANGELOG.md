# Changelog

All notable changes to `sqlmesh-observability`. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/). Until 1.0, any release may include breaking changes.

The package needs SQLMesh's execution-observation API
([SQLMesh #6051](https://github.com/SQLMesh/sqlmesh/pull/6051)), first released in SQLMesh 0.237.0.
The pre-releases up to 0.1.0a8 were tested against SQLMesh `main`.

## [Unreleased]

## [0.2.0] - 2026-12-16

### Added

- **`install(..., enabled=False)` records nothing.** Plans and runs are not observed and no tables
  are created, while `sqlmesh-observe` commands keep using the other settings. See
  [Store less, or nothing](https://w4n2.github.io/sqlmesh-observability/configuration/#store-less-or-nothing).

### Fixed

- A report URL whose view is a name every JavaScript object has, such as `#toString`, now opens the
  dashboard like any other unknown view, instead of a blank page.

### Security

- Releases are built with hash-pinned tools and commit-pinned GitHub Actions, and the wheel and
  sdist are compared with the tagged source before they can be published.
- `SECURITY.md` says how to report a vulnerability and how to verify a release.

## [0.2.0b1] - 2026-12-16

A pre-release of 0.2.0 with the same code, to try the new release process.

## [0.1.1] - 2026-12-16

### Fixed

- **A model that fails while SQLMesh creates or migrates its table is now named in the log.** The
  plan was logged as failed, but no `model_runs` row said which model failed. The model now gets a
  `failure` row with the error message and no interval.
- **A model that fails without a failing audit now counts as failing.** `status`, `monitor`, and the
  report looked only at audits and metrics, so a model whose query or table creation failed showed
  as passing and sent no alert. It is now an open issue, `model run` or `table setup`, with its
  error message, until the model next succeeds. `status` exits 1 for it by default. Alert targets
  receive a new `kind`, `run`, with the status `run error`.
- **A run that SQLMesh restarts is no longer logged with failed models.** When the environment
  changes during a `run`, SQLMesh stops it before the next model and starts again. The models it
  had not run yet were logged as failures.

### Changed

- The report's data format is now version 3: issues can have the kind `run`, with an `error`.

## [0.1.0] - 2026-12-14

The first release on a released SQLMesh, and the first beta.

### Changed

- **Beta.** The package is out of pre-alpha. Breaking changes are still possible before 1.0 and
  are marked **Breaking** here.

- **Requires SQLMesh 0.237.0 or newer**, the first release with the execution-observation API.
  Installing the package from PyPI now pulls in a released SQLMesh; CI, the docs build, and the
  release workflow test against the PyPI release instead of a pinned SQLMesh `main` commit.

- **Report styling and chart UX:** refined light and dark surface contrast, typography, form
  controls, table spacing, and model metadata layout; metric charts now draw gradient area fills,
  dashed expected-band edges, inline legends, latest-value summaries, and an active point indicator
  with clamped tooltips; dashboard bar charts show zero-day baseline markers, summary stats, and
  column hover highlights; lineage graphs add directional arrows, focus-edge highlighting, and
  labeled filter groups.
- **Fewer warehouse queries per run.** The passive monitors measure up to 50 tables per query
  instead of one query per table, and each run replaces earlier metric and schema rows in a few
  statements instead of one or two per model. A time column whose type SQLMesh does not know (a
  model over an undeclared source) is described once per table and remembered in a new
  `time_columns` log table, instead of on every run. On a 550-model project this cuts the
  package's queries per daily run from 2,289 to 43; on MotherDuck the package adds 4.5s to a 78s
  daily run. See [Performance](https://w4n2.github.io/sqlmesh-observability/performance/). The log upgrades itself on the next
  write.

- **Changes under 1% are no longer flagged** by the anomaly audits and monitors:
  `spike_failure_percent_threshold` and `drop_failure_percent_threshold` now default to `1`
  instead of off. A table that rarely changes size was flagged each time it gained a row. Set
  them to `NULL` (audits) or `None` (monitors) for the old behavior.
- **Open issues are what the latest check found.** An audit's failure stays open until a later
  plan or run checks that audit again, instead of for as long as its interval's own latest result
  is a failure. Incremental models never re-check old days, so every failure used to stay open,
  and the model stayed "warning", for good.

### Added

- **Slack alerts:** `SlackAlerts`, an `alert_target` for `sqlmesh-observe monitor` that posts each
  owner's new issues to Slack, through an incoming webhook or a bot token with a channel per
  owner. Messages stay within Slack's size limits, and a rejected or failed post raises, so
  `monitor` sends the issues again on its next run. See
  [Alerts](https://w4n2.github.io/sqlmesh-observability/alerts/#slack).
- Alert targets receive `environment=` in `send()`.
- `seasonality := day_of_week` for `volume_anomaly`, `column_anomaly`, and `dimension_anomaly`,
  and `"seasonality": "day_of_week"` for the `volume` and `freshness` monitors: compare a day
  only with the same weekday. For tables with a weekly pattern. See
  [Weekly patterns](https://w4n2.github.io/sqlmesh-observability/audits/#weekly-patterns).
- `min_rows` for `dimension_anomaly`: skip values averaging fewer rows a day than this.
- `scripts/benchmark.py`: builds a generated project of any size and measures what the package
  adds to plans and runs, on DuckDB or MotherDuck.
- `scripts/replay.py`: replays 14 months of real public data (NYC 311 requests and Hacker News,
  from MotherDuck's sample data) one day at a time and reports how often each audit and monitor
  fires.

### Fixed

- **DuckDB and MotherDuck:** a write that took longer than `flush_timeout` (60s) kept running
  after the plan or run moved on, on the same connection SQLMesh was using, which could break
  SQLMesh's own queries. On these engines a plan or run now waits until the write finishes.
- The schema monitor recorded only one of several models whose queries and settings were
  identical, because their snapshot identifiers are the same.
- **Outages stopped being flagged after a day or two.** The empty days of a source that stopped
  became the history they were compared with. `volume_anomaly` now flags a day with no rows while
  enough of its history is from before the gap (the first 8 days with the defaults), and the
  `volume` and `freshness` monitors keep flagging a table that stays empty or stale until it
  recovers.
- The expected range shown for a count, lag, or null rate could go below 0 (or a null rate above
  1).
- `freshness_anomaly` failed the plan on a FULL model, which has no interval: `@end_ts` is
  undefined there. Its lag is now measured against the execution time. Run
  `sqlmesh-observe init-audits --force` to update copied audits.

### Docs

- The Audits page explains how the anomaly audits decide, shows what a failure looks like, and
  gives examples for every audit, a settings guide, and a complete model. `relationships` and
  `row_count_matches` need the other model in `depends_on` when `to` is a SQLMesh model.

## [0.1.0a8] - 2026-12-02

### Added

- A `relationships` audit, the same check as dbt's `relationships` test, which SQLMesh has no
  built-in for: every non-null key in a model exists in another table. Blocking by default; takes
  `condition` and `to_condition` filters. Run `sqlmesh-observe init-audits` to copy it in.
- A `row_count_matches` audit, like dbt_utils' `equal_rowcount`: this model's row count matches
  another table's, exactly or within `tolerance_percent`. Blocking by default.
- A `dimension_anomaly` audit, like Elementary's `dimension_anomalies`: row counts per value of
  a column, each scored against its own history, so one segment vanishing is caught even when
  the total is normal. Scores the 100 largest values by default (`max_dimensions`).
- A [Coming from dbt](https://w4n2.github.io/sqlmesh-observability/dbt-tests/) docs page mapping
  each dbt, dbt_utils, dbt_expectations, and Elementary test to its SQLMesh built-in audit or to
  this package's audits and monitors.

## [0.1.0a7] - 2026-12-02

### Changed

- **CLI output** follows SQLMesh's console: colour and symbols in a terminal, plain text in CI,
  and errors that say what to do next. `report` prints a health summary and the file's size;
  `init-audits` lists each file as written, unchanged, or differs; `serve` prints its address.
- **`monitor` messages collapse repeats.** One audit or metric failing on several intervals is one
  line with the date range and the summed failing rows, instead of one line per interval. Targets
  still receive one `alerts` entry per interval, now with a `rows` field.

### Added

- `sqlmesh-observe status`: model health and open issues in the terminal, or one model's audits,
  monitors (with a trend line), schema changes, and runs. `--fail-on` sets the exit code for CI;
  `--json` prints JSON.
- `monitor --dry-run`, `monitor --fail-on`, and `monitor --json`; `report --open`.
- After a plan or run, a short summary when the passive monitors find an anomaly or a schema
  change in it. Clean runs print nothing extra. `install(..., console_summary=False)` turns it
  off.
- Postgres and BigQuery are tested end to end: the live warehouse scenario runs on a Postgres
  server in CI on every push (`tests/test_postgres.py`), and on BigQuery by hand
  (`tests/test_bigquery.py`). The table-name checks run for Postgres and BigQuery as well as
  Snowflake.
- MotherDuck is tested end to end by hand (`tests/test_motherduck.py`).
- A [Warehouses](https://w4n2.github.io/sqlmesh-observability/warehouses/) docs page: what each
  part of the package needs from the warehouse, Snowflake grants and login, and table name case.

### Fixed

- **BigQuery:** `volume_anomaly` and `column_anomaly` failed with "Operands of / cannot be
  literal NULL" when `spike_failure_percent_threshold` or `drop_failure_percent_threshold` was
  unset (the default). If you copied the audits with `init-audits`, run
  `sqlmesh-observe init-audits --force` to update them.

## [0.1.0a6] - 2026-12-01

### Changed

- README and docs: screenshots of the dashboard (light and dark), models list, model page,
  lineage, and incidents, captured by `scripts/screenshots.py`; a warehouse support table.
- The report's top bar keeps every tab visible down to about 1,220 px wide: the search box
  narrows and the theme and last-plan labels drop to icons.
- A failed write to the run log (wrong grants, a missing schema, an engine quirk) now shows as
  a SQLMesh warning, once per process, instead of only in debug logs. Runs are still never
  failed by the package.

## [0.1.0a5] - 2026-11-28

### Added

- CI runs the test suite on Python 3.9 to 3.13.
- A nightly workflow tests against SQLMesh `main` and opens an issue when a SQLMesh release ships
  the execution-observation API.
- PyPI project links and classifiers, and a `py.typed` marker so type checkers use the package's
  annotations.
- An end-to-end test on a real Snowflake account (`tests/test_snowflake.py`), run by hand. It is
  skipped unless `SNOWFLAKE_*` variables are set.

### Fixed

- **Snowflake:** nothing was logged. The package created its tables with quoted lower-case names
  that its own reads, unquoted, could not find. Table and column names are now in the
  warehouse's case (upper case on Snowflake), so `OBSERVABILITY.INVOCATIONS` works unquoted.
- **Snowflake:** passive volume, freshness, and column metrics failed, because their queries
  dropped the quotes around SQLMesh's lower-case `sqlmesh__<schema>` physical schemas.
- Without Playwright installed (Python 3.9), the browser tests failed to collect instead of
  skipping.

## [0.1.0a4] - 2026-11-27

### Fixed

- Standalone audits were logged with no model, and the report showed them as a model named
  `None`. They are now logged under their own name and appear in lineage as `AUDIT` nodes.
- Model names drop a shared catalog even when some names (standalone audits) have none.
- Lineage card names use the room left beside the downstream count instead of a fixed length.

## [0.1.0a3] - 2026-11-27 [YANKED]

Yanked: standalone audits were logged without a model name. Use 0.1.0a4.

### Added

- **Lineage view** built from SQLMesh state: a layered graph around one model with depth,
  direction, and issues-only controls, at most 150 models (20 per column) with the rest folded
  into "+N more"; cards show status, schema, kind, owner, downstream count, and failing audits and
  anomalous metrics by name.
- **Impact view**: models with open issues ranked by how many models depend on them.
- Downstream counts on open issues, the models list, and model pages; a lineage panel on each
  model page; downstream names in the no-JavaScript fallback.
- Browser tests (Playwright, headless Chromium) for the report renderer.
- CI for lint, types, and tests on every push and pull request.

### Changed

- **Breaking:** the report's data format is now `schema_version` 2 (adds lineage and per-issue
  impact). A page that meets an unknown version shows only the no-JavaScript summary.

### Fixed

- Re-sorting or filtering a long list started mid-list at the old scroll position.

## [0.1.0a2] - 2026-11-26

First release on PyPI.

### Added

- Warehouse log of plans, runs, model runs, and audit results, keyed by model version, written
  through SQLMesh's execution-observation API (`install()` in `config.py`).
- Package anomaly audits (`volume_anomaly`, `freshness_anomaly`, `column_anomaly`) and passive
  volume, freshness, schema, and column monitors scored at read time.
- `sqlmesh-observe report`: one offline HTML file for 500 to 1,500+ models, with the data embedded
  as versioned JSON (`schema_version` 1) and drawn in the browser: dashboard, model tree, windowed
  lists, model pages, charts with expected bands, and a no-JavaScript fallback. `--history`
  limits stored intervals per model (default 30).
- `sqlmesh-observe serve`: the same page as a read-only web app, plus `GET /data.json`.
- `sqlmesh-observe monitor`: one grouped message per owner for new failures and anomalies.
- A tag-triggered release workflow with PyPI trusted publishing.

[Unreleased]: https://github.com/W4N2/sqlmesh-observability/compare/v0.2.0...HEAD
[0.2.0]: https://github.com/W4N2/sqlmesh-observability/compare/v0.1.1...v0.2.0
[0.2.0b1]: https://github.com/W4N2/sqlmesh-observability/compare/v0.1.1...v0.2.0b1
[0.1.1]: https://github.com/W4N2/sqlmesh-observability/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/W4N2/sqlmesh-observability/compare/v0.1.0a8...v0.1.0
[0.1.0a8]: https://github.com/W4N2/sqlmesh-observability/compare/v0.1.0a7...v0.1.0a8
[0.1.0a7]: https://github.com/W4N2/sqlmesh-observability/compare/v0.1.0a6...v0.1.0a7
[0.1.0a6]: https://github.com/W4N2/sqlmesh-observability/compare/v0.1.0a5...v0.1.0a6
[0.1.0a5]: https://github.com/W4N2/sqlmesh-observability/compare/v0.1.0a4...v0.1.0a5
[0.1.0a4]: https://github.com/W4N2/sqlmesh-observability/compare/v0.1.0a3...v0.1.0a4
[0.1.0a3]: https://github.com/W4N2/sqlmesh-observability/compare/v0.1.0a2...v0.1.0a3
[0.1.0a2]: https://github.com/W4N2/sqlmesh-observability/releases/tag/v0.1.0a2
