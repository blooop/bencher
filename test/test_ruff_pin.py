"""The ruff in pyproject.toml must stay on the minor of the ruff hook in .pre-commit-config.yaml.

ruff.toml selects ALL rules, so a new ruff minor turns on new rules.  CI runs ``pixi
update`` before ``pixi run ci``, so the pyproject cap, not pixi.lock, decides which ruff
CI lints with.  The cap must admit the hook's version and no later minor, it must name an
exact patch release so that no new ruff arrives without a bump, and Dependabot must not
open a pull request that moves it to a new minor.
"""

import re
import tomllib
from pathlib import Path

import yaml
from packaging.requirements import Requirement
from packaging.version import Version

ROOT = Path(__file__).resolve().parents[1]
PYPROJECT = ROOT / "pyproject.toml"
PRE_COMMIT = ROOT / ".pre-commit-config.yaml"
DEPENDABOT = ROOT / ".github" / "dependabot.yml"


def pyproject_ruff() -> Requirement:
    with PYPROJECT.open("rb") as handle:
        extras = tomllib.load(handle)["project"]["optional-dependencies"]
    found = [
        Requirement(spec) for specs in extras.values() for spec in specs if spec.startswith("ruff")
    ]
    found = [req for req in found if req.name == "ruff"]
    if len(found) != 1:
        raise AssertionError(f"expected one ruff requirement in {PYPROJECT.name}, got {found}")
    return found[0]


def hook_ruff() -> Version:
    config = yaml.safe_load(PRE_COMMIT.read_text(encoding="utf-8"))
    revs = [
        repo["rev"]
        for repo in config["repos"]
        if repo.get("repo", "").rstrip("/").endswith("astral-sh/ruff-pre-commit")
    ]
    if len(revs) != 1:
        raise AssertionError(f"expected one ruff-pre-commit repo in {PRE_COMMIT.name}, got {revs}")
    return Version(re.sub(r"^v", "", revs[0]))


def test_pyproject_ruff_admits_the_hook_version():
    hook = hook_ruff()
    req = pyproject_ruff()
    assert req.specifier.contains(hook), (
        f"{PRE_COMMIT.name} runs ruff {hook}, but {PYPROJECT.name} asks for {req}"
    )


def test_pyproject_ruff_admits_no_later_minor():
    hook = hook_ruff()
    req = pyproject_ruff()
    next_minor = Version(f"{hook.major}.{hook.minor + 1}.0")
    assert not req.specifier.contains(next_minor), (
        f"{PYPROJECT.name} asks for {req}, which lets `pixi update` take ruff {next_minor};"
        f" the hook in {PRE_COMMIT.name} is on {hook.major}.{hook.minor}"
    )


def test_pyproject_ruff_is_capped_at_an_exact_patch():
    req = pyproject_ruff()
    caps = [spec for spec in req.specifier if spec.operator == "<="]
    assert len(caps) == 1, (
        f"{PYPROJECT.name} asks for {req}; cap ruff with `<=` at the exact patch release"
        " that was checked, so `pixi update` takes no new ruff without a bump"
    )
    assert len(Version(caps[0].version).release) == 3, (
        f"{PYPROJECT.name} caps ruff at {caps[0].version}; name the full X.Y.Z release"
    )


def test_dependabot_ignores_ruff_minor_bumps():
    config = yaml.safe_load(DEPENDABOT.read_text(encoding="utf-8"))
    pip = [u for u in config["updates"] if u["package-ecosystem"] == "pip"]
    assert len(pip) == 1, f"expected one pip entry in {DEPENDABOT.name}"
    ignored = {
        update_type
        for rule in pip[0].get("ignore", [])
        if rule.get("dependency-name") == "ruff"
        for update_type in rule.get("update-types", [])
    }
    assert {"version-update:semver-major", "version-update:semver-minor"} <= ignored, (
        f"{DEPENDABOT.name} would open a pull request that moves ruff past the hook's minor"
    )
