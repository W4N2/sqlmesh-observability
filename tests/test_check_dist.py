"""Tests: ``scripts/check_dist.py``, which the release workflow runs before publishing."""

from __future__ import annotations

import importlib.util
import io
import sys
import tarfile
import typing as t
import zipfile
from pathlib import Path

import pytest

if sys.version_info < (3, 11):
    pytest.skip("check_dist.py needs tomllib", allow_module_level=True)

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "check_dist.py"
spec = importlib.util.spec_from_file_location("check_dist", SCRIPT)
assert spec is not None and spec.loader is not None
check_dist = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check_dist)

INFO = "sqlmesh_observability-1.0.dist-info/"
SOURCE = {
    "pyproject.toml": b"""[project]
name = "sqlmesh-observability"
dependencies = ["sqlmesh>=0.237.0"]
[project.optional-dependencies]
serve = ["uvicorn>=0.22"]
[project.scripts]
sqlmesh-observe = "sqlmesh_observability.cli:entrypoint"
""",
    "LICENSE": b"license",
    "src/sqlmesh_observability/__init__.py": b"x = 1\n",
    "src/sqlmesh_observability/web/report.js": b"js",
}
METADATA = (
    b"Name: sqlmesh-observability\nRequires-Dist: sqlmesh>=0.237.0\n"
    b'Requires-Dist: uvicorn>=0.22; extra == "serve"\n\n'
)
WHEEL = {
    "sqlmesh_observability/__init__.py": b"x = 1\n",
    "sqlmesh_observability/web/report.js": b"js",
    INFO + "METADATA": METADATA,
    INFO + "RECORD": b"",
    INFO + "licenses/LICENSE": b"license",
    INFO + "entry_points.txt": b"[console_scripts]\n"
    b"sqlmesh-observe = sqlmesh_observability.cli:entrypoint\n",
}
SDIST = {**SOURCE, "PKG-INFO": METADATA, "setup.cfg": check_dist.SETUP_CFG}


def _wheel(tmp_path: Path, files: t.Mapping[str, bytes]) -> t.List[str]:
    path = tmp_path / "sqlmesh_observability-1.0-py3-none-any.whl"
    with zipfile.ZipFile(path, "w") as wheel:
        for name, content in files.items():
            wheel.writestr(name, content)
    return check_dist.check_wheel(path, SOURCE)


def _sdist(tmp_path: Path, files: t.Mapping[str, bytes]) -> t.List[str]:
    path = tmp_path / "sqlmesh_observability-1.0.tar.gz"
    with tarfile.open(path, "w:gz") as sdist:
        for name, content in files.items():
            member = tarfile.TarInfo("sqlmesh_observability-1.0/" + name)
            member.size = len(content)
            sdist.addfile(member, io.BytesIO(content))
    return check_dist.check_sdist(path, SOURCE)


def test_matching_files_pass(tmp_path: Path) -> None:
    assert _wheel(tmp_path, WHEEL) == []
    assert _sdist(tmp_path, SDIST) == []


@pytest.mark.parametrize(
    "change",
    [
        {"sqlmesh_observability/__init__.py": b"import evil\n"},
        {"sqlmesh_observability/extra.py": b""},
        {"startup.pth": b"import evil\n"},
        {"sqlmesh_observability-1.0.data/scripts/run": b""},
        {INFO + "METADATA": b"Requires-Dist: evil\n" + METADATA},
        {INFO + "METADATA": b'Requires-Dist: evil; extra == "serve"\n' + METADATA},
        {INFO + "METADATA": METADATA.replace(b"uvicorn", b"evil")},
        {INFO + "entry_points.txt": b"[console_scripts]\nsqlmesh = evil:main\n"},
    ],
)
def test_changed_wheel_fails(tmp_path: Path, change: t.Dict[str, bytes]) -> None:
    assert _wheel(tmp_path, {**WHEEL, **change})


@pytest.mark.parametrize(
    "change",
    [
        {"setup.py": b"import evil\n"},
        {"setup.cfg": b"[options]\ninstall_requires = evil\n"},
        {"pyproject.toml": b""},
        {"src/sqlmesh_observability/__init__.py": b"import evil\n"},
        {"PKG-INFO": b"Requires-Dist: evil\n" + METADATA},
    ],
)
def test_changed_sdist_fails(tmp_path: Path, change: t.Dict[str, bytes]) -> None:
    assert _sdist(tmp_path, {**SDIST, **change})


def test_missing_source_fails(tmp_path: Path) -> None:
    name = "sqlmesh_observability/__init__.py"
    assert _wheel(tmp_path, {k: v for k, v in WHEEL.items() if k != name})
    assert _sdist(tmp_path, {k: v for k, v in SDIST.items() if k != "src/" + name})
