# Contributing

## Sign-off

Every commit must carry a `Signed-off-by:` line from its human author, certifying the [Developer Certificate of Origin](https://developercertificate.org/):

```bash
git commit -s -m "feat: ..."
```

Only human authors sign off. Commits must not carry AI or tool attribution trailers (for example a `Co-Authored-By:` line for an assistant).

## Signed commits

Commits must be cryptographically signed (GPG or SSH):

```bash
git config commit.gpgsign true
git commit -S -s -m "..."
```

The [DCO GitHub App](https://github.com/apps/dco) fails a pull request when any of its commits has no `Signed-off-by:` line. Cryptographic signing is not enforced yet.

## Pull requests

Changes reach `main` only through a pull request. These checks must pass, with no exceptions:

- `lint` and every `test` job.
- `DCO`: every commit is signed off.
- `zizmor`: no unsafe workflow changes, such as an action that isn't pinned to a commit.
- `dependency-review`: no new dependency with a known vulnerability of moderate severity or higher.
- CodeQL: no new security alert of medium severity or higher, and no new code error.

If a check fails because of an outage, such as a package server refusing a download, rerun it with
`gh run rerun <run-id> --failed`.

The code owner in `.github/CODEOWNERS` must also approve. GitHub doesn't let authors approve their
own pull requests, so a repository admin can override the review requirement, but not the checks:

```bash
gh pr merge --admin --squash
```

## Development

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
python -m playwright install chromium   # for the report's browser tests
scripts/ci.sh    # lint, format, types, Python 3.9 syntax, and tests
```

`tests/test_report_browser.py` opens generated reports in headless Chromium and checks what the
page draws: every view, filters from the URL, the model tree, long lists, expanding a row to its
chart, the theme switch, and phone widths. Without Playwright's Chromium these tests skip; CI
installs it and fails if they are skipped.

To test against an unreleased SQLMesh, install a local checkout first
(`pip install -e /path/to/sqlmesh -e ".[dev]"`); `scripts/test-against-sqlmesh-main.sh` runs the
suite against SQLMesh `main`.

See [AGENTS.md](AGENTS.md) for the project's design rules.

### Live warehouse tests

The rest of the suite runs on DuckDB. `tests/live_scenario.py` runs one short prod history on a
real warehouse and checks the log, monitors, audits, report, and `monitor` against it. Each
engine has a small test file that describes its connection and skips unless its variables are
set (`REQUIRE_<ENGINE>_TESTS=1` turns a skip into a failure). The scenario works in schemas with
a random suffix and drops them afterwards. Run these after changes to SQL the package sends to
the warehouse.

**Postgres** runs in CI on every push, against a Postgres container. Locally:

```bash
docker run -d --name sqlmesh-obs-pg -p 55432:5432 \
    -e POSTGRES_USER=obs -e POSTGRES_PASSWORD=obs -e POSTGRES_DB=obs postgres:16-alpine
POSTGRES_HOST=localhost POSTGRES_PORT=55432 POSTGRES_USER=obs POSTGRES_PASSWORD=obs \
    POSTGRES_DATABASE=obs pytest tests/test_postgres.py -v
```

**BigQuery** runs by hand only, with your own Google login
(`gcloud auth application-default login`), in a project with billing on (the free sandbox
refuses writes). Each query is capped at 1 GB billed, and a run bills about 1 GB in total:

```bash
BIGQUERY_PROJECT=my-project BIGQUERY_LOCATION=US pytest tests/test_bigquery.py -v
```

**MotherDuck** runs by hand only, in a scratch database. Keep the token in a file rather than
your shell history:

```bash
MOTHERDUCK_TOKEN=$(cat ~/.motherduck/token) MOTHERDUCK_DATABASE=sqlmesh_obs_test \
    pytest tests/test_motherduck.py -v
```

**Snowflake** runs by hand only. Point it at a scratch database:

```bash
pip install "snowflake-connector-python[secure-local-storage]"
export SNOWFLAKE_ACCOUNT=... SNOWFLAKE_USER=... SNOWFLAKE_WAREHOUSE=... SNOWFLAKE_DATABASE=...
export SNOWFLAKE_ROLE=...                                # optional
export SNOWFLAKE_PRIVATE_KEY_PATH=~/.snowflake/key.p8   # key pair; or SNOWFLAKE_PASSWORD=...,
                                                        # or SNOWFLAKE_AUTHENTICATOR=externalbrowser
pytest tests/test_snowflake.py -v
```

Browser login works only on accounts with single sign-on set up.

To add an engine, describe it with an `Engine` in a new `tests/test_<engine>.py` (see
`test_postgres.py`) and add its adapter to `tests/test_identifier_case.py`, which checks the
package's table names on each engine without a server.

## Releasing

Releases are published to PyPI by `.github/workflows/release.yml` when a version tag is pushed.
The tag sets the version (setuptools_scm), and PyPI trusted publishing authorizes the upload, so
no API token is stored anywhere.

Before tagging, move `CHANGELOG.md`'s `[Unreleased]` entries under the new version with
today's date, and update the compare links at the bottom. Merge that through a pull request, then
tag the merged commit on `main`. A pushed `v*` tag can't be moved or deleted, so a mistake means
using the next version.

```bash
git tag -s v0.1.1 -m "v0.1.1"   # or -a if signing isn't set up
git push origin v0.1.1
```

The workflow checks that the tag is on `main`, runs lint, types, and tests, and builds the sdist
and wheel with the hash-pinned tools in `.github/release/requirements.txt`. It then checks that
the version matches the tag and that the files match the tagged source
(`scripts/check_dist.py`), and publishes from the `pypi` GitHub environment. That last job waits
for approval. Before approving, check that you pushed the tag yourself and that its commit is the
one you meant to release. Use a pre-release tag (`b`, `rc`) to try a risky change on PyPI
before the final release.

### Release tools

Dependabot proposes updates to the pinned GitHub Actions and build tools once a version is a week
old. To change the tools by hand, edit `.github/release/requirements.in` and run the command at
the top of `.github/release/requirements.txt`.

### If a release is compromised

1. Stop more uploads: reject any waiting `pypi` deployment, and remove the trusted publisher in
   the PyPI project's settings.
2. [Yank](https://docs.pypi.org/project-management/yanking/) the release, and report it to
   security@pypi.org. A yanked version still installs for anyone who pins it, so PyPI may need
   to remove malicious files.
3. End other sessions and change credentials on the GitHub and PyPI accounts, then review recent
   commits, tags, workflow runs, and collaborators.
4. Publish a GitHub security advisory that names the bad versions and what they did.
5. Release a clean, higher version. PyPI never lets a filename be used again.
