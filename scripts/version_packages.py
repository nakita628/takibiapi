"""Applies the changesets in ``.changeset/`` (its README says what they are): bumps the packages they
name, writes the changelogs, deletes the files, and prints the release as a title and its notes.
Without changesets it does nothing.

``release.yml`` runs it for the release pull request. With ``--check`` it changes no file and only
says what it would release, or what is wrong with the changesets; CI runs that.
"""

from __future__ import annotations

import re
import subprocess
import sys
import textwrap
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORE = "takibiapi"  # the package the others are built on


def numbers(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


@dataclass
class Package:
    name: str
    version: str
    requirement: str | None  # on CORE, as pyproject.toml has it
    changes: dict[str, list[str]] = field(default_factory=lambda: {"major": [], "minor": [], "patch": []})

    @property
    def released(self) -> bool:
        return any(self.changes.values())

    @property
    def next_version(self) -> str:
        major, minor, patch = numbers(self.version)
        if self.changes["major"]:
            return f"{major + 1}.0.0"
        if self.changes["minor"]:
            return f"{major}.{minor + 1}.0"
        return f"{major}.{minor}.{patch + 1}" if self.changes["patch"] else self.version

    @property
    def notes(self) -> str:
        sections: list[str] = []
        for level, changes in self.changes.items():
            if changes:
                items = "\n".join("- " + textwrap.indent(change, "  ").strip() for change in changes)
                sections.append(f"### {level.title()} Changes\n\n{items}\n")
        return "\n".join(sections)


def read_packages() -> dict[str, Package]:
    packages: dict[str, Package] = {}
    for file in sorted(ROOT.glob("packages/*/pyproject.toml")):
        project = tomllib.loads(file.read_text())["project"]
        requirement = next((r for r in project["dependencies"] if re.match(rf"{CORE}\b", r)), None)
        packages[project["name"]] = Package(project["name"], project["version"], requirement)
    return packages


def read_changesets(packages: dict[str, Package]) -> list[Path]:
    """Puts the text of every changeset under the packages it names."""
    files = sorted(file for file in ROOT.glob(".changeset/*.md") if file.name != "README.md")
    for file in files:
        changeset = re.fullmatch(r"---\n(.+?)\n---\n(.*)", file.read_text(), re.DOTALL)
        if changeset is None or not changeset[2].strip():
            sys.exit(f'.changeset/{file.name}: expected `"<package>": <level>` lines between two `---`, then a text')
        for line in changeset[1].splitlines():
            entry = re.fullmatch(r"""(["']?)([\w-]+)\1: *(major|minor|patch)""", line)
            if entry is None or entry[2] not in packages:
                names = ", ".join(packages)
                sys.exit(f".changeset/{file.name}: `{line}` is not one of {names} with major, minor or patch")
            packages[entry[2]].changes[entry[3]].append(changeset[2].strip())
    return files


def check_unreleased_code(packages: dict[str, Package]) -> None:
    """CI tests the packages of this workspace together, so they are only known to work together as they
    are here: none may be left out of a release with code that is not on PyPI."""
    for package in packages.values():
        tag = f"{package.name}-v{package.version}"
        code = [f"packages/{package.name}/{directory}" for directory in ("python", "src")]
        status = subprocess.run(["git", "diff", "--quiet", tag, "--", *code], cwd=ROOT, check=False).returncode
        if status > 1:
            sys.exit(f"{package.name} {package.version} has no tag {tag}: release it first, or run `git fetch --tags`")
        if status == 1 and not package.released:
            sys.exit(f"{package.name} has changed since {tag}, so it needs a changeset too")


def update_requirement(package: Package, core: str) -> str:
    """The requirement on CORE that ``package`` is released with."""
    bounds = re.fullmatch(rf"{CORE}>=([\d.]+),<([\d.]+)", package.requirement or "")
    if bounds is None:
        sys.exit(f"{package.name}: expected a requirement like `{CORE}>=1.2.3,<2`, got `{package.requirement}`")
    floor, ceiling = bounds.groups()
    major, minor, _ = numbers(core)
    fits = numbers(core) < numbers(ceiling)
    if package.released and floor != core:  # its new code has only been tested with this CORE
        package.changes["patch" if fits else "minor"].append(f"Require {CORE} {core}")
        floor = core
    elif not fits:  # its code is the one on PyPI, which works with this CORE too
        package.changes["patch"].append(f"Allow {CORE} {major}.{minor}")
    return f"{CORE}>={floor},<{major + 1 if major else f'0.{minor + 1}'}"


def main() -> None:
    packages = read_packages()
    changesets = read_changesets(packages)
    if not changesets:
        return
    check_unreleased_code(packages)

    edited: dict[Path, str] = {}

    def edit(path: str, old: str, new: str) -> None:
        file = ROOT / path
        text = edited.get(file) or file.read_text()
        if text.count(old) != 1:
            sys.exit(f"{path}: expected {old.strip()!r} once, found it {text.count(old)} times")
        edited[file] = text.replace(old, new)

    core = packages[CORE]
    released: list[Package] = []
    for package in [core, *(package for package in packages.values() if package is not core)]:
        requirement = update_requirement(package, core.next_version) if package is not core else None
        if not package.released:
            continue
        released.append(package)
        name, version, new = package.name, package.version, package.next_version
        directory = f"packages/{name}"
        edit(f"{directory}/pyproject.toml", f'\nversion = "{version}"\n', f'\nversion = "{new}"\n')
        if requirement is not None:
            edit(f"{directory}/pyproject.toml", f'"{package.requirement}"', f'"{requirement}"')
        module = f"{directory}/python/{name.replace('-', '_')}/__init__.py"
        edit(module, f'\n__version__ = "{version}"\n', f'\n__version__ = "{new}"\n')
        edit(f"{directory}/CHANGELOG.md", f"# {name}\n\n", f"# {name}\n\n## {new}\n\n{package.notes}\n")
        edit("uv.lock", f'\nname = "{name}"\nversion = "{version}"\n', f'\nname = "{name}"\nversion = "{new}"\n')

    if "--check" not in sys.argv[1:]:
        for file, text in edited.items():
            file.write_text(text)
        for file in changesets:
            file.unlink()
    print("Release " + ", ".join(f"{package.name} {package.next_version}" for package in released))
    for package in released:
        print(f"\n## {package.name} {package.next_version}\n\n{package.notes}", end="")


if __name__ == "__main__":
    main()
