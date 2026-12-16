"""Check that a built wheel and sdist hold only this repository's files, unchanged.

    python -I scripts/check_dist.py dist

The release workflow runs this before publishing, so a compromised build tool cannot add or change
code, a dependency, or a command. Uses only the standard library (Python 3.11+) and git.
"""

from __future__ import annotations

import configparser
import re
import subprocess
import sys
import tarfile
import typing as t
import zipfile
from email.parser import BytesParser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PACKAGE_SUFFIXES = (".py", ".sql", ".js", ".css", ".typed")
DIST_INFO = {"METADATA", "WHEEL", "RECORD", "entry_points.txt", "top_level.txt"}
SETUP_CFG = b"[egg_info]\ntag_build = \ntag_date = 0\n"


def tracked(root: Path) -> t.Dict[str, bytes]:
    """``{path: content}`` of every file in the checked-out commit."""

    def git(*args: str) -> bytes:
        return subprocess.run(
            ["git", "-C", str(root), *args], check=True, capture_output=True
        ).stdout

    names = git("ls-tree", "-r", "-z", "--name-only", "HEAD").decode().split("\0")
    return {name: git("show", f"HEAD:{name}") for name in names if name}


def _project(source: t.Mapping[str, bytes]) -> t.Dict[str, t.Any]:
    import tomllib

    return tomllib.loads(source["pyproject.toml"].decode())["project"]


def _requirement(text: str) -> str:
    """``name`` and version limits in one spelling, without the marker."""
    found = re.match(r"([\w.\-]+(?:\[[^\]]*\])?)(.*)", text.partition(";")[0].replace(" ", ""))
    if found is None:
        return text
    return found[1].lower() + ",".join(sorted(found[2].split(",")))


def _dependency_problems(
    metadata: bytes, project: t.Mapping[str, t.Any], where: str
) -> t.List[str]:
    """Compare required and optional dependencies. An optional one's marker is not compared,
    because the build backend rewrites it."""
    found = BytesParser().parsebytes(metadata).get_all("Requires-Dist") or []
    extras = [r for group in project.get("optional-dependencies", {}).values() for r in group]
    problems = []
    for kind, built, declared in (
        ("required", [r for r in found if "extra ==" not in r], project.get("dependencies", [])),
        ("optional", [r for r in found if "extra ==" in r], extras),
    ):
        actual = sorted(map(_requirement, built))
        expected = sorted(map(_requirement, declared))
        if kind == "required" and any(";" in r for r in built) != any(";" in r for r in declared):
            problems.append(f"{where}: a required dependency's marker changed")
        if actual != expected:
            problems.append(f"{where}: {kind} dependencies are {actual}, expected {expected}")
    return problems


def check_wheel(path: Path, source: t.Mapping[str, bytes]) -> t.List[str]:
    expected = {
        name[len("src/") :]: content
        for name, content in source.items()
        if name.startswith("src/") and name.endswith(PACKAGE_SUFFIXES)
    }
    project = _project(source)
    problems: t.List[str] = []
    with zipfile.ZipFile(path) as wheel:
        names = [n for n in wheel.namelist() if not n.endswith("/")]
        if len(names) != len(set(names)):
            problems.append("wheel: duplicate file names")
        info = "-".join(path.name.split("-")[:2]) + ".dist-info/"
        for name in names:
            content = wheel.read(name)
            if name.startswith(info):
                rest = name[len(info) :]
                if rest.startswith("licenses/"):
                    if source.get(rest[len("licenses/") :]) != content:
                        problems.append(f"wheel: {name} differs from the source")
                elif rest not in DIST_INFO:
                    problems.append(f"wheel: unexpected file {name}")
            elif name not in expected:
                problems.append(f"wheel: unexpected file {name}")
            elif expected[name] != content:
                problems.append(f"wheel: {name} differs from the source")
        problems += [f"wheel: missing {name}" for name in sorted(set(expected) - set(names))]

        if info + "METADATA" in names:
            problems += _dependency_problems(wheel.read(info + "METADATA"), project, "wheel")
        else:
            problems.append("wheel: missing METADATA")
        entry_points = configparser.ConfigParser()
        if info + "entry_points.txt" in names:
            entry_points.read_string(wheel.read(info + "entry_points.txt").decode())
        found = {section: dict(entry_points[section]) for section in entry_points.sections()}
        if found != {"console_scripts": project["scripts"]}:
            problems.append(f"wheel: unexpected entry points {found}")
    return problems


def check_sdist(path: Path, source: t.Mapping[str, bytes]) -> t.List[str]:
    problems: t.List[str] = []
    top = path.name[: -len(".tar.gz")] + "/"
    seen = set()
    with tarfile.open(path) as sdist:
        for member in sdist.getmembers():
            if member.isdir():
                continue
            name = member.name[len(top) :] if member.name.startswith(top) else None
            handle = sdist.extractfile(member) if member.isfile() else None
            if name is None or handle is None or name in seen:
                problems.append(f"sdist: unexpected entry {member.name}")
                continue
            seen.add(name)
            content = handle.read()
            if name in source:
                if source[name] != content:
                    problems.append(f"sdist: {name} differs from the source")
            elif name == "PKG-INFO":
                problems += _dependency_problems(content, _project(source), "sdist")
            elif name == "setup.cfg":
                if content.strip() != SETUP_CFG.strip():
                    problems.append("sdist: setup.cfg is not the generated one")
            elif not name.startswith("src/sqlmesh_observability.egg-info/"):
                problems.append(f"sdist: unexpected file {name}")
    needed = {n for n in source if n == "pyproject.toml" or n.startswith("src/")}
    problems += [f"sdist: missing {name}" for name in sorted(needed - seen)]
    return problems


def main(dist: Path) -> int:
    files = sorted(p for p in dist.iterdir())
    wheels = [p for p in files if p.name.endswith(".whl")]
    sdists = [p for p in files if p.name.endswith(".tar.gz")]
    if len(files) != 2 or len(wheels) != 1 or len(sdists) != 1:
        print(f"expected one wheel and one sdist, found {[p.name for p in files]}")
        return 1
    source = tracked(ROOT)
    problems = check_wheel(wheels[0], source) + check_sdist(sdists[0], source)
    print("\n".join(problems) or "ok: the wheel and sdist match the source")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1])))
