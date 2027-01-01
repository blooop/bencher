"""The declared rerun support window, the environments that resolve it, and the viewer must agree.

Bencher embeds the rerun web viewer by asking a CDN for a viewer whose version
matches the ``rerun-sdk`` that recorded the ``.rrd`` file.  That version is read off
the installed distribution, so the pairing is exact for free — what the ``rerun``
extra has to state is which *minors* bencher was tested against, since that is where
this still-alpha API reshapes archetypes, blueprint types and ``rerun.chunk``.
Patches inside a minor are fixes to a format bencher already round-trips, so the
window floats across them.

CI tests the two ends of the window: the default environment resolves the newest
minor, and a pixi feature pins the oldest.  The minors in between have no job, and the
window may span any number of them.  The oldest moves only when a test fails on it or
bencher needs a newer rerun feature, so a new rerun release raises the cap and nothing
else.  These tests keep both rerun distributions on the same window, require an
environment that pins its oldest minor, keep the environments that install the extra
free to resolve its newest, and keep the no-metadata viewer fallback inside the
window — so a version bump cannot land half-done.
"""

import tomllib
import unittest
from importlib.metadata import PackageNotFoundError, version as get_package_version
from pathlib import Path
from unittest import mock

from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
from packaging.version import Version

from bencher.utils_rrd import _get_rerun_version

RERUN_PACKAGES = ("rerun-sdk", "rerun-notebook")
PYPROJECT = Path(__file__).resolve().parents[1] / "pyproject.toml"


def load_pyproject() -> dict:
    with PYPROJECT.open("rb") as handle:
        return tomllib.load(handle)


def declared_rerun_specifiers() -> dict[str, SpecifierSet]:
    """The version specifiers declared by the ``rerun`` extra, keyed by package name."""
    requirements = [
        Requirement(spec) for spec in load_pyproject()["project"]["optional-dependencies"]["rerun"]
    ]
    return {req.name: req.specifier for req in requirements}


def declared_floor(specifier: SpecifierSet) -> Version:
    """The lowest version a specifier admits, as its ``>=`` clause names it."""
    floors = [Version(clause.version) for clause in specifier if clause.operator == ">="]
    if len(floors) != 1:
        raise AssertionError(f"expected exactly one >= clause, got {specifier}")
    return floors[0]


def declared_ceiling(specifier: SpecifierSet) -> Version:
    """The exclusive upper bound a specifier names, as its ``<`` clause names it."""
    ceilings = [Version(clause.version) for clause in specifier if clause.operator == "<"]
    if len(ceilings) != 1:
        raise AssertionError(f"expected exactly one < clause, got {specifier}")
    return ceilings[0]


def declared_minors(specifier: SpecifierSet) -> set[int]:
    """The ``0.x`` minors a window admits, from its floor up to its exclusive ceiling."""
    floor, ceiling = declared_floor(specifier), declared_ceiling(specifier)
    if floor.major != ceiling.major:
        raise AssertionError(f"window {specifier} spans major versions")
    return set(range(floor.minor, ceiling.minor))


def pinned_minors_by_feature() -> dict[str, set[int]]:
    """The rerun minors each ``rerun-*`` pixi feature pins, keyed by feature name."""
    features = load_pyproject()["tool"]["pixi"].get("feature", {})
    pinned = {}
    for name, feature in features.items():
        spec = feature.get("pypi-dependencies", {}).get("rerun-sdk")
        if spec is not None:
            pinned[name] = declared_minors(SpecifierSet(spec))
    return pinned


def features_by_environment() -> dict[str, list[str]]:
    """The features each pixi environment is built from, keyed by environment name."""
    environments = load_pyproject()["tool"]["pixi"]["environments"]
    return {
        name: environment["features"] if isinstance(environment, dict) else environment
        for name, environment in environments.items()
    }


class TestDeclaredRerunPin(unittest.TestCase):
    """The ``rerun`` extra names a window whose two ends environments resolve."""

    def setUp(self):
        self.specifiers = declared_rerun_specifiers()
        assert sorted(self.specifiers) == sorted(RERUN_PACKAGES)

    def test_each_window_admits_every_patch_of_its_minors(self):
        """A patch fixes a format bencher round-trips; a minor reshapes the API."""
        for name in RERUN_PACKAGES:
            with self.subTest(package=name):
                specifier = self.specifiers[name]
                floor = declared_floor(specifier)
                minors = declared_minors(specifier)
                assert minors, f"{name} {specifier} admits no whole minor"
                for minor in sorted(minors):
                    for patch in (0, 99):
                        assert specifier.contains(f"{floor.major}.{minor}.{patch}"), (
                            f"{name} {specifier} does not admit all of {floor.major}.{minor}.x"
                        )
                for outside in (
                    f"{floor.major}.{max(minors) + 1}.0",
                    f"{floor.major}.{min(minors) - 1}.99",
                ):
                    assert not specifier.contains(outside), (
                        f"{name} {specifier} reaches outside its minors to {outside}"
                    )

    def test_both_rerun_packages_declare_the_same_window(self):
        """``rerun-notebook`` ships the viewer assets for its matching ``rerun-sdk``."""
        windows = {str(self.specifiers[name]) for name in RERUN_PACKAGES}
        assert len(windows) == 1, f"rerun packages disagree on window: {windows}"

    def test_the_oldest_minor_is_pinned_by_an_environment(self):
        """Nothing resolves the oldest minor by itself, so an environment has to pin it."""
        oldest = min(declared_minors(self.specifiers["rerun-sdk"]))
        pinned = pinned_minors_by_feature()
        environments = features_by_environment()
        assert any(
            pinned.get(feature) == {oldest}
            for features in environments.values()
            for feature in features
        ), (
            f"no environment pins 0.{oldest}, the oldest rerun minor the window names, so "
            f"nothing tests it: pinned {pinned}, environments {environments}"
        )

    def test_environments_with_the_extra_are_free_to_resolve_the_newest_minor(self):
        """A rerun pin next to the extra would hold the newest minor out of CI."""
        pixi = load_pyproject()["tool"]["pixi"]
        assert "rerun-sdk" not in pixi["pypi-dependencies"], "every environment pins rerun-sdk"
        pinned = pinned_minors_by_feature()
        environments = features_by_environment()
        assert "rerun" in environments["default"], "the default environment lacks the rerun extra"
        for name, features in environments.items():
            if "rerun" in features:
                with self.subTest(environment=name):
                    assert not pinned.keys() & set(features), (
                        f"environment {name} installs the rerun extra and also pins rerun-sdk"
                    )

    def test_pinned_features_stay_inside_the_declared_window(self):
        declared = self.specifiers["rerun-sdk"]
        for feature, minors in pinned_minors_by_feature().items():
            with self.subTest(feature=feature):
                assert minors <= declared_minors(declared), (
                    f"feature {feature} pins a rerun minor outside {declared}"
                )

    def test_installed_rerun_packages_satisfy_the_declared_pin(self):
        for name in RERUN_PACKAGES:
            with self.subTest(package=name):
                try:
                    installed = get_package_version(name)
                except PackageNotFoundError:  # pragma: no cover - rerun extra is always installed
                    self.skipTest(f"{name} is not installed")
                assert self.specifiers[name].contains(installed, prereleases=True), (
                    f"installed {name} {installed} violates declared {self.specifiers[name]}"
                )

    def test_viewer_fallback_version_is_within_the_declared_pin(self):
        """With no ``rerun-sdk`` installed, the CDN viewer version is still a supported one."""
        with mock.patch("bencher.utils_rrd.get_package_version", side_effect=PackageNotFoundError):
            fallback = _get_rerun_version()
        assert self.specifiers["rerun-sdk"].contains(fallback, prereleases=True), (
            f"viewer fallback {fallback} violates declared rerun-sdk pin "
            f"{self.specifiers['rerun-sdk']}"
        )


if __name__ == "__main__":
    unittest.main()
