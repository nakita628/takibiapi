"""version_packages.py on a small workspace: takibiapi, and two packages built on it."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).with_name("version_packages.py")
PACKAGES = {
    "takibiapi": ("0.2.0", None),
    "takibi-swagger-ui": ("0.1.2", "takibiapi>=0.1.0,<0.3"),
    "zopy-takibiapi": ("0.3.0", "takibiapi>=0.2.0,<0.3"),
}


class Workspace:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.write("scripts/version_packages.py", SCRIPT.read_text())
        self.write(".changeset/README.md", "# Changesets\n")
        lock = "version = 1\n"
        for name, (version, requirement) in PACKAGES.items():
            dependencies = f'["{requirement}", "zopy>=0.1.1"]' if requirement else "[]"
            self.write(
                f"packages/{name}/pyproject.toml",
                f'[project]\nname = "{name}"\nversion = "{version}"\ndependencies = {dependencies}\n',
            )
            self.write(self.module(name), f'"""{name}."""\n\n__version__ = "{version}"\n')
            self.write(
                f"packages/{name}/CHANGELOG.md", f"# {name}\n\n## {version}\n\n### Minor Changes\n\n- Initial release\n"
            )
            lock += (
                f'\n[[package]]\nname = "{name}"\nversion = "{version}"\nsource = {{ editable = "packages/{name}" }}\n'
            )
        self.write("uv.lock", lock)
        self.git("init", "--quiet")
        self.commit()
        for name, (version, _) in PACKAGES.items():
            self.git("tag", f"{name}-v{version}")

    @staticmethod
    def module(name: str) -> str:
        return f"packages/{name}/python/{name.replace('-', '_')}/__init__.py"

    def write(self, path: str, text: str) -> None:
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text)

    def read(self, path: str) -> str:
        return (self.root / path).read_text()

    def git(self, *args: str) -> str:
        identity = ["-c", "user.name=test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false"]
        return subprocess.run(
            ["git", *identity, *args], cwd=self.root, check=True, capture_output=True, text=True
        ).stdout

    def commit(self) -> None:
        self.git("add", "--all")
        self.git("commit", "--quiet", "--allow-empty", "--message", "change")

    def change(self, name: str) -> None:
        self.write(self.module(name), self.read(self.module(name)) + "\nchanged = True\n")

    def changeset(self, name: str, text: str, **levels: str) -> None:
        lines = "".join(f'"{package.replace("_", "-")}": {level}\n' for package, level in levels.items())
        self.write(f".changeset/{name}.md", f"---\n{lines}---\n\n{text}\n")

    def run(self, *args: str) -> subprocess.CompletedProcess[str]:
        """Runs the script on what is committed."""
        self.commit()
        script = self.root / "scripts/version_packages.py"
        return subprocess.run([sys.executable, script, *args], check=False, capture_output=True, text=True)

    def release(self) -> str:
        result = self.run()
        assert result.returncode == 0, result.stderr
        return result.stdout

    def requirement(self, name: str) -> str:
        return self.read(f"packages/{name}/pyproject.toml").split('dependencies = ["')[1].split('"')[0]


@pytest.fixture
def workspace(tmp_path: Path) -> Workspace:
    return Workspace(tmp_path)


def test_without_changesets_nothing_happens(workspace: Workspace) -> None:
    workspace.change("takibiapi")
    assert workspace.release() == ""
    assert workspace.git("status", "--porcelain") == ""


def test_a_release(workspace: Workspace) -> None:
    workspace.change("takibiapi")
    workspace.change("zopy-takibiapi")
    workspace.changeset(
        "hook", "`defaultHook`:\n\n```python\nTakibiAPI()\n```", takibiapi="minor", zopy_takibiapi="minor"
    )
    workspace.changeset("router", "Fix the router", takibiapi="patch")

    assert workspace.release() == (
        "Release takibiapi 0.3.0, takibi-swagger-ui 0.1.3, zopy-takibiapi 0.4.0\n"
        "\n## takibiapi 0.3.0\n"
        "\n### Minor Changes\n\n- `defaultHook`:\n\n  ```python\n  TakibiAPI()\n  ```\n"
        "\n### Patch Changes\n\n- Fix the router\n"
        "\n## takibi-swagger-ui 0.1.3\n"
        "\n### Patch Changes\n\n- Allow takibiapi 0.3\n"
        "\n## zopy-takibiapi 0.4.0\n"
        "\n### Minor Changes\n\n- `defaultHook`:\n\n  ```python\n  TakibiAPI()\n  ```\n- Require takibiapi 0.3.0\n"
    )
    assert workspace.read("packages/zopy-takibiapi/pyproject.toml") == (
        '[project]\nname = "zopy-takibiapi"\nversion = "0.4.0"\n'
        'dependencies = ["takibiapi>=0.3.0,<0.4", "zopy>=0.1.1"]\n'
    )
    assert workspace.requirement("takibi-swagger-ui") == "takibiapi>=0.1.0,<0.4"
    assert '\n__version__ = "0.3.0"\n' in workspace.read(workspace.module("takibiapi"))
    assert workspace.read("packages/takibi-swagger-ui/CHANGELOG.md") == (
        "# takibi-swagger-ui\n\n## 0.1.3\n\n### Patch Changes\n\n- Allow takibiapi 0.3\n"
        "\n## 0.1.2\n\n### Minor Changes\n\n- Initial release\n"
    )
    assert [line for line in workspace.read("uv.lock").splitlines() if line.startswith("version")] == [
        "version = 1",
        'version = "0.3.0"',
        'version = "0.1.3"',
        'version = "0.4.0"',
    ]
    # Every file above, and the changesets are gone.
    assert len(workspace.git("status", "--porcelain").splitlines()) == 3 * 3 + 1 + 2
    assert [file.name for file in (workspace.root / ".changeset").iterdir()] == ["README.md"]


def test_a_patch_of_takibiapi_leaves_the_others_alone(workspace: Workspace) -> None:
    workspace.changeset("fix", "Fix", takibiapi="patch")
    assert workspace.release().startswith("Release takibiapi 0.2.1\n")
    assert workspace.requirement("zopy-takibiapi") == "takibiapi>=0.2.0,<0.3"


def test_a_package_requires_the_takibiapi_it_was_tested_with(workspace: Workspace) -> None:
    workspace.changeset("fix", "Fix", takibiapi="patch", zopy_takibiapi="patch")
    assert "\n- Fix\n- Require takibiapi 0.2.1\n" in workspace.release()
    assert workspace.requirement("zopy-takibiapi") == "takibiapi>=0.2.1,<0.3"


def test_a_package_released_on_its_own(workspace: Workspace) -> None:
    workspace.changeset("fix", "Fix", zopy_takibiapi="patch")
    assert (
        workspace.release() == "Release zopy-takibiapi 0.3.1\n\n## zopy-takibiapi 0.3.1\n\n### Patch Changes\n\n- Fix\n"
    )
    assert workspace.requirement("zopy-takibiapi") == "takibiapi>=0.2.0,<0.3"


def test_requiring_a_new_minor_of_takibiapi_is_a_minor(workspace: Workspace) -> None:
    workspace.changeset("feature", "Feature", takibiapi="minor", zopy_takibiapi="patch")
    assert "zopy-takibiapi 0.4.0" in workspace.release()


def test_a_major(workspace: Workspace) -> None:
    workspace.changeset("stable", "Stable", takibiapi="major")
    assert workspace.release().startswith("Release takibiapi 1.0.0, takibi-swagger-ui 0.1.3, zopy-takibiapi 0.3.1\n")
    assert workspace.requirement("zopy-takibiapi") == "takibiapi>=0.2.0,<2"


def test_check_changes_no_file(workspace: Workspace) -> None:
    workspace.changeset("feature", "Feature", takibiapi="minor")
    assert workspace.run("--check").stdout.startswith("Release takibiapi 0.3.0, ")
    assert workspace.git("status", "--porcelain") == ""


def test_code_that_no_changeset_names(workspace: Workspace) -> None:
    workspace.change("takibiapi")
    workspace.changeset("fix", "Fix", zopy_takibiapi="patch")
    result = workspace.run()
    assert result.returncode == 1
    assert result.stderr == "takibiapi has changed since takibiapi-v0.2.0, so it needs a changeset too\n"
    assert workspace.git("status", "--porcelain") == ""


def test_a_version_that_is_not_released_yet(workspace: Workspace) -> None:
    workspace.git("tag", "--delete", "takibiapi-v0.2.0")
    workspace.changeset("fix", "Fix", takibiapi="patch")
    result = workspace.run()
    assert result.returncode == 1
    assert "takibiapi 0.2.0 has no tag takibiapi-v0.2.0" in result.stderr


@pytest.mark.parametrize(
    ("changeset", "message"),
    [
        (
            '---\n"takibi": patch\n---\n\nFix\n',
            '`"takibi": patch` is not one of takibi-swagger-ui, takibiapi, zopy-takibiapi',
        ),
        ('---\n"takibiapi": fix\n---\n\nFix\n', '`"takibiapi": fix` is not one of'),
        ('---\n"takibiapi": patch\n---\n', "then a text"),
        ("Fix\n", "expected `"),
    ],
)
def test_a_malformed_changeset(workspace: Workspace, changeset: str, message: str) -> None:
    workspace.write(".changeset/bad.md", changeset)
    result = workspace.run("--check")
    assert result.returncode == 1
    assert result.stderr.startswith(".changeset/bad.md: ")
    assert message in result.stderr


def test_quotes_are_optional(workspace: Workspace) -> None:
    workspace.write(".changeset/fix.md", "---\ntakibiapi: patch\n'zopy-takibiapi': patch\n---\n\nFix\n")
    assert workspace.release().startswith("Release takibiapi 0.2.1, zopy-takibiapi 0.3.1\n")
