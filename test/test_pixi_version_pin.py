"""The pixi that the devcontainer Dockerfile installs must satisfy ``requires-pixi``.

``requires-pixi`` in pyproject.toml is the oldest pixi that can parse the workspace.
The Dockerfile pins its own pixi with ``ARG PIXI_VERSION``.  If one moves without the
other, a container built from the Dockerfile stops in post-create.  CI does not see
it: the devcontainer workflow builds the image but never runs pixi in it.
"""

import re
import tomllib
from pathlib import Path

from packaging.specifiers import SpecifierSet
from packaging.version import Version

ROOT = Path(__file__).resolve().parents[1]
DOCKERFILE = ROOT / ".devcontainer" / "Dockerfile"
PYPROJECT = ROOT / "pyproject.toml"


def dockerfile_pixi_version() -> Version:
    matches = re.findall(
        r"^ARG PIXI_VERSION=v?(\S+)$", DOCKERFILE.read_text(encoding="utf-8"), re.MULTILINE
    )
    if len(matches) != 1:
        raise AssertionError(f"expected one ARG PIXI_VERSION in {DOCKERFILE}, got {matches}")
    return Version(matches[0])


def required_pixi() -> SpecifierSet:
    with PYPROJECT.open("rb") as handle:
        return SpecifierSet(tomllib.load(handle)["tool"]["pixi"]["workspace"]["requires-pixi"])


def test_dockerfile_pixi_satisfies_requires_pixi():
    pinned = dockerfile_pixi_version()
    required = required_pixi()
    assert pinned in required, (
        f"{DOCKERFILE.name} installs pixi {pinned}, but pyproject.toml requires {required}"
    )
