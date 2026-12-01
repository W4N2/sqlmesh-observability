"""The live scenario (``live_scenario.py``) on a real Snowflake account.

Skipped unless ``SNOWFLAKE_ACCOUNT`` and the other required variables are set
(``REQUIRE_SNOWFLAKE_TESTS=1`` makes a skip a failure). Settings are read only when SQLMesh loads
the generated ``config.py``; nothing secret is written to disk:

    SNOWFLAKE_ACCOUNT, SNOWFLAKE_USER, SNOWFLAKE_WAREHOUSE, SNOWFLAKE_DATABASE   required
    SNOWFLAKE_ROLE                                                               optional
    one of:
      SNOWFLAKE_PRIVATE_KEY_PATH (or SNOWFLAKE_PRIVATE_KEY, PEM text), with
      SNOWFLAKE_PRIVATE_KEY_PASSPHRASE when the key is encrypted
      SNOWFLAKE_PASSWORD
      SNOWFLAKE_AUTHENTICATOR=externalbrowser   single sign-on accounts only

Use a scratch database. With browser login, each new connection can open a login tab.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from live_scenario import Engine, require, run
from test_report import collector  # noqa: F401  (a fixture)

require(
    "snowflake",
    ("SNOWFLAKE_ACCOUNT", "SNOWFLAKE_USER", "SNOWFLAKE_WAREHOUSE", "SNOWFLAKE_DATABASE"),
    "snowflake.connector",
    "sqlmesh[snowflake]",
)

pytestmark = pytest.mark.snowflake

SNOWFLAKE = Engine(
    dialect="snowflake",
    connection="""SnowflakeConnectionConfig(
        concurrent_tasks=1 if os.environ.get("SNOWFLAKE_AUTHENTICATOR") else 4,
        **{
            key: os.environ[name]
            for key, name in {
                "account": "SNOWFLAKE_ACCOUNT",
                "user": "SNOWFLAKE_USER",
                "warehouse": "SNOWFLAKE_WAREHOUSE",
                "database": "SNOWFLAKE_DATABASE",
                "role": "SNOWFLAKE_ROLE",
                "authenticator": "SNOWFLAKE_AUTHENTICATOR",
                "password": "SNOWFLAKE_PASSWORD",
                "private_key": "SNOWFLAKE_PRIVATE_KEY",
                "private_key_path": "SNOWFLAKE_PRIVATE_KEY_PATH",
                "private_key_passphrase": "SNOWFLAKE_PRIVATE_KEY_PASSPHRASE",
            }.items()
            if os.environ.get(name)
        },
    )""",
    rows=lambda day, n: f"SELECT DATE '{day}', SEQ4(), 'ok' FROM TABLE(GENERATOR(ROWCOUNT => {n}))",
    upper=True,
)


@pytest.mark.usefixtures("collector")
def test_snowflake_end_to_end(tmp_path: Path) -> None:
    run(tmp_path, SNOWFLAKE)
