# Security

## Report a vulnerability

Please don't open a public issue with the details. Use **Report a vulnerability** on the
repository's [Security tab](https://github.com/W4N2/sqlmesh-observability/security). If that
button is missing, open an issue that only asks for a private contact.

Fixes go into the latest release. Older versions are not patched.

## How releases are protected

- PyPI accepts uploads from this repository's `release.yml` workflow through trusted publishing.
  The project stores no PyPI token in GitHub.
- Publishing waits for a maintainer's approval.
- GitHub Actions are pinned to commits, and build tools to hashes.
- Before publishing, a separate job that installs nothing compares the wheel and sdist with the
  tagged source. Extra or changed code, dependencies, or commands stop the release.
- PyPI publishes a signed attestation for each file. It links the file to the workflow and commit
  that built it.

These steps protect against a changed build or a stolen upload token. They can't protect against
malicious code that was committed to this repository and then released by a maintainer's account.

## Protect your project

`install()` runs inside your SQLMesh process, so the package has the same warehouse access as
SQLMesh. That is true of any package `config.py` imports.

- **Pin versions and hashes.** Use a lock file, such as `uv.lock`, or
  `uv pip compile --generate-hashes` with `pip install --require-hashes`. A new release then
  can't reach you until you update the lock.
- **Wait before updating.** Malicious releases are often found within days.
  `uv pip compile --exclude-newer <date>` ignores anything uploaded after that date.
- **Check where a release came from.** Each file's page on
  [PyPI](https://pypi.org/project/sqlmesh-observability/#files) shows its attestation. The
  publisher should be `release.yml` in `W4N2/sqlmesh-observability`.
- **Limit the warehouse role.** See
  [Warehouses](https://w4n2.github.io/sqlmesh-observability/warehouses/) for the grants the log
  needs.

## Sensitive data

The log can hold audit SQL, error messages, and, with `sample_rows`, rows from your models. To
store less, or nothing, see
[Configuration](https://w4n2.github.io/sqlmesh-observability/configuration/#store-less-or-nothing).
Reports contain the same data. `sqlmesh-observe serve` has no login and listens only on your own
machine by default, so put it behind your own authentication before using `--host` to expose it.
