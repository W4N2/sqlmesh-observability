# Warehouses

The package uses the connections SQLMesh already has. Nothing extra is installed in the
warehouse, and SQLMesh state is only read, through SQLMesh's state reader.

✅ tested end to end · ⚠️ known to need changes · ⬜ not tested yet

| Warehouse | Status | Notes |
| --- | :-: | --- |
| DuckDB | ✅ | Every push, in CI |
| Postgres | ✅ | Every push, in CI, against a Postgres server |
| Snowflake | ✅ | By hand, on a real account (`tests/test_snowflake.py`) |
| BigQuery | ✅ | By hand, on a real project (`tests/test_bigquery.py`) |
| MotherDuck | ✅ | By hand, on a real account (`tests/test_motherduck.py`) |
| GCP Postgres | ⬜ | Postgres through Cloud SQL's connector |
| Databricks | ⬜ | |
| Redshift | ⬜ | |
| Trino | ⬜ | |
| Spark | ⬜ | |
| Athena | ⬜ | |
| MSSQL | ⬜ | |
| Azure SQL | ⬜ | |
| Fabric | ⬜ | |
| MySQL | ⬜ | |
| StarRocks | ⬜ | |
| RisingWave | ⬜ | |
| Db2 | ⬜ | |
| ClickHouse | ⚠️ | Deletes and transactions work differently there; the log writer likely needs changes |

These are the engines SQLMesh supports. The package uses only SQL that SQLMesh writes for each
engine, so an untested one may well work; adding it to the tests is described in
[CONTRIBUTING.md](https://github.com/W4N2/sqlmesh-observability/blob/main/CONTRIBUTING.md#live-warehouse-tests).

## What it needs

| Part | Connection | Needs |
| --- | --- | --- |
| The run log | the gateway passed to `install()` | Create the log schema (`observability` by default) and tables in it. Insert and delete rows in those tables. |
| Passive monitors and failing-row samples | the default gateway | Read the models' physical tables, which SQLMesh's own role can already do. |
| `report`, `serve`, `monitor` | the gateway passed to `install()`, and its state connection | Read the log tables and SQLMesh state. `monitor` also writes one table, `alert_watermarks`. |

When the log lives in the same warehouse as the models and uses SQLMesh's own role, that role
can already create schemas, so there is nothing to grant.

If a write fails, the plan or run is not affected. SQLMesh shows a warning such as:

```text
sqlmesh-observability could not write the run log in schema observability:
ProgrammingError: ... Runs are unaffected.
```

Each distinct failure is shown once per process. The usual causes are a missing grant and a
schema name the role can't create.

## Table and column names

Log tables and columns are created in the warehouse's own case for unquoted names: upper case on
Snowflake, lower case on DuckDB, MotherDuck, Postgres, and BigQuery. Query them without quotes, as you would any other table:

```sql
SELECT model_name, audit_name, interval_start, violation_count
FROM observability.audit_results
WHERE status = 'fail'
ORDER BY interval_start DESC;
```

On Snowflake this reads `OBSERVABILITY.AUDIT_RESULTS`. A quoted `schema` argument
(`install(..., schema='"Observability"')`) keeps its exact case.

## DuckDB

Nothing to set up. The log goes to the gateway's database file, next to the models.

## MotherDuck

Nothing to set up beyond the connection. SQLMesh attaches only the database named in the
gateway's `database`, so the log schema is created in that database, next to the models. The
token needs write access to it. Keep the token out of `config.py`, for example
`token=os.environ["MOTHERDUCK_TOKEN"]`.

## Postgres

The role needs to create the log schema in the database, which the role SQLMesh runs as usually
can. For a separate role:

```sql
GRANT CREATE ON DATABASE analytics TO sqlmesh_runner;
```

To let another role read the log:

```sql
GRANT USAGE ON SCHEMA observability TO reporting;
GRANT SELECT ON ALL TABLES IN SCHEMA observability TO reporting;
ALTER DEFAULT PRIVILEGES FOR ROLE sqlmesh_runner IN SCHEMA observability
    GRANT SELECT ON TABLES TO reporting;
```

Postgres folds unquoted names to lower case, so the log tables read as
`observability.audit_results`.

## Snowflake

### Grants

The role needs to use the warehouse and create the log schema in the database. The role that
runs SQLMesh plans already has both. For a separate role, for example in a test account:

```sql
CREATE ROLE IF NOT EXISTS SQLMESH_RUNNER;
GRANT USAGE ON WAREHOUSE TRANSFORMING TO ROLE SQLMESH_RUNNER;
GRANT USAGE, CREATE SCHEMA ON DATABASE ANALYTICS TO ROLE SQLMESH_RUNNER;
```

The role then owns the log schema it creates, and every table in it.

To let another role read the log, for example one that runs `sqlmesh-observe serve`:

```sql
GRANT USAGE ON SCHEMA ANALYTICS.OBSERVABILITY TO ROLE REPORTING;
GRANT SELECT ON ALL TABLES IN SCHEMA ANALYTICS.OBSERVABILITY TO ROLE REPORTING;
GRANT SELECT ON FUTURE TABLES IN SCHEMA ANALYTICS.OBSERVABILITY TO ROLE REPORTING;
```

`serve` and `report` also read SQLMesh state through the gateway's state connection, so that
role needs access to the state as well.

### Logging in

The package connects the way the gateway is configured. For scheduled runs and CI, use key-pair
login with a service user:

```sql
CREATE USER IF NOT EXISTS SQLMESH_SERVICE
  TYPE = SERVICE
  DEFAULT_ROLE = SQLMESH_RUNNER
  DEFAULT_WAREHOUSE = TRANSFORMING
  RSA_PUBLIC_KEY = 'MIIBIjANBgkq...';
GRANT ROLE SQLMESH_RUNNER TO USER SQLMESH_SERVICE;
```

```python
# config.py
import os

from sqlmesh.core.config import Config, GatewayConfig, SnowflakeConnectionConfig
from sqlmesh_observability import install

config = install(
    Config(
        gateways={
            "snowflake": GatewayConfig(
                connection=SnowflakeConnectionConfig(
                    account=os.environ["SNOWFLAKE_ACCOUNT"],
                    user="SQLMESH_SERVICE",
                    role="SQLMESH_RUNNER",
                    warehouse="TRANSFORMING",
                    database="ANALYTICS",
                    private_key_path=os.environ["SNOWFLAKE_PRIVATE_KEY_PATH"],
                ),
            )
        },
        default_gateway="snowflake",
    ),
    "snowflake",
)
```

Browser login (`authenticator="externalbrowser"`) works only on accounts with single sign-on
set up through an identity provider. Otherwise Snowflake rejects it with error 390190. Every
new connection can open a login tab, and `report` and `monitor` open their own.

### Testing

`tests/test_snowflake.py` runs a short history on a real account. It skips unless the
`SNOWFLAKE_*` variables are set, and creates and drops its own schemas. See
[CONTRIBUTING.md](https://github.com/W4N2/sqlmesh-observability/blob/main/CONTRIBUTING.md#snowflake).

## BigQuery

The log is a dataset in the gateway's project, and the log tables are tables in it. The account
SQLMesh runs as needs to create datasets and run queries that write data. The BigQuery User and
BigQuery Data Editor roles on the project cover both, and SQLMesh needs the same.

BigQuery's free sandbox (a project without billing) refuses `INSERT`, `DELETE`, and `MERGE`, so
neither SQLMesh nor the log works in it. With billing on, the log adds a few small queries per
run. BigQuery bills each query at least 10 MB, so set `maximum_bytes_billed` on the connection
if you want a cap per query.

The anomaly audits copied by `init-audits` before 0.1.0a7 fail on BigQuery when the percent
thresholds are unset. Run `sqlmesh-observe init-audits --force` to update them.
