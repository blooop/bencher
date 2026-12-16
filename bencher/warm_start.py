"""Which recorded samples may seed an ``optimize`` study, and as what trials.

A seed is a trial the study did not run. It is only worth adding when the study would
have read the same number for that design itself, so a sample is a seed only when:

* it was measured under the study's tag and the study's constant inputs. An input
  that one side holds constant and the other sweeps counts when the sample's value
  equals the constant. A constant that one side sets and the other does not record
  is unknown, so the sample is left out;
* each searched input lies in the study's search space: inside its bounds, on its
  integer grid, among its choices;
* in an aggregating study (``aggregate=`` or ``repeats > 1``), it belongs to a complete
  group: the design measured at every value of every aggregated input and at every
  repeat ``1..repeats``, exactly once each. The group becomes one trial whose values
  are the study's own ``agg_fn`` over the group, as the objective computes them.

A seed's params are the study's searched inputs only: never ``repeat``, a time
coordinate or an aggregated input.
"""

from __future__ import annotations

import logging
import math
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from functools import cached_property
from itertools import product
from typing import TYPE_CHECKING, Any

import numpy as np

from bencher.optional_deps import optuna
from bencher.optuna_conversions import sweep_var_to_optuna_dist

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping, Sequence

logger = logging.getLogger(__name__)

WARM_STARTED = "bencher_warm_started"


def _plain(value: Any) -> Any:
    return value.item() if isinstance(value, np.generic) else value


def same_value(a: Any, b: Any) -> bool:
    """Whether two recorded input values name the same setting."""
    a, b = _plain(a), _plain(b)
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if isinstance(a, int | float) and isinstance(b, int | float):
        return math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-12)
    try:
        return bool(a == b)
    except Exception:  # noqa: BLE001 - an incomparable pair is not equal
        return False


@dataclass(frozen=True)
class SeedSpec:
    """What a seed must match: the study's own search, constants, tag and aggregation."""

    searched: Sequence[Any]
    agg_vars: Sequence[Any]
    repeats: int
    agg_callable: Callable[[list], Any] | None
    constants: Mapping[str, Any]
    tag: str
    target_names: Sequence[str]

    @property
    def aggregates(self) -> bool:
        return self.agg_callable is not None

    def slots(self) -> list[tuple[tuple, int]] | None:
        """Every (aggregated values, repeat) a design is measured at, or None if unknown."""
        try:
            combos = list(product(*(v.values() for v in self.agg_vars))) if self.agg_vars else [()]
        except Exception:
            logger.debug("warm start: an aggregated input cannot list its values", exc_info=True)
            return None
        return [(combo, rep) for combo in combos for rep in range(1, self.repeats + 1)]

    @cached_property
    def distributions(self) -> dict[str, Any]:
        """The study's search space: one optuna distribution per searched input."""
        return {v.name: sweep_var_to_optuna_dist(v) for v in self.searched}

    def contains(self, name: str, value: Any) -> bool:
        """Whether the study's search space holds *value* for the searched input *name*."""
        dist = self.distributions[name]
        try:
            return bool(dist._contains(dist.to_internal_repr(_plain(value))))  # noqa: SLF001
        except Exception:  # noqa: BLE001 - a value the distribution cannot hold is outside
            return False

    def make_trial(self, params: dict, values: Sequence[Any]) -> optuna.trial.FrozenTrial:
        return optuna.trial.create_trial(
            params=params,
            distributions=self.distributions,
            values=[float(v) for v in values],
            user_attrs={WARM_STARTED: True},
        )


@dataclass
class LeftOut:
    """The samples a warm start did not use, by reason, for one log line."""

    recorded: int = 0
    reasons: Counter = field(default_factory=Counter)
    names: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))

    def add(self, reason: str, n: int = 1, name: str | None = None) -> None:
        if n <= 0:
            return
        self.reasons[reason] += n
        if name is not None:
            self.names[reason].add(name)

    def log(self) -> None:
        total = sum(self.reasons.values())
        if not total:
            return
        parts = []
        for reason, n in self.reasons.most_common():
            names = sorted(self.names.get(reason, ()))
            parts.append(f"{n} {reason}" + (f" ({', '.join(names)})" if names else ""))
        logger.info(
            "Warm start left out %d of %d recorded samples: %s",
            total,
            self.recorded,
            "; ".join(parts),
        )


OTHER_TAG = "under another tag"
OTHER_CONSTANT = "under other constants"
UNRECORDED = "with no record of an input the study sets"
UNSET_BY_STUDY = "that set an input the study does not"
INCOMPLETE = "outside a complete aggregate group"
OUTSIDE = "outside the study's search space"


@dataclass(frozen=True)
class Sample:
    """One recorded evaluation: every input it records, its repeat, its target values."""

    inputs: Mapping[str, Any]
    repeat: int
    values: Sequence[Any]


def _usable(sample: Sample, spec: SeedSpec, left_out: LeftOut) -> bool:
    """Whether *sample* was measured under the study's constants, with every input known."""
    for name, value in spec.constants.items():
        if name not in sample.inputs:
            left_out.add(UNRECORDED, name=name)
            return False
        if not same_value(sample.inputs[name], value):
            left_out.add(OTHER_CONSTANT, name=name)
            return False
    known = {v.name for v in spec.searched} | {v.name for v in spec.agg_vars} | set(spec.constants)
    for name in sample.inputs:
        if name not in known:
            left_out.add(UNSET_BY_STUDY, name=name)
            return False
    for var in [*spec.searched, *spec.agg_vars]:
        if var.name not in sample.inputs:
            left_out.add(UNRECORDED, name=var.name)
            return False
    for var in spec.searched:
        if not spec.contains(var.name, sample.inputs[var.name]):
            left_out.add(OUTSIDE, name=var.name)
            return False
    return True


def _design(sample: Sample, spec: SeedSpec) -> dict:
    return {v.name: _plain(sample.inputs[v.name]) for v in spec.searched}


def _slot_of(sample: Sample, spec: SeedSpec, slots: list[tuple[tuple, int]]) -> int | None:
    for i, (combo, rep) in enumerate(slots):
        if rep == sample.repeat and all(
            same_value(sample.inputs[v.name], c) for v, c in zip(spec.agg_vars, combo, strict=True)
        ):
            return i
    return None


def seeds_from_samples(
    samples: Iterable[Sample], spec: SeedSpec, left_out: LeftOut
) -> list[optuna.trial.FrozenTrial]:
    """The trials that *samples* give a study described by *spec*."""
    usable = [s for s in samples if _usable(s, spec, left_out)]
    trials: list[optuna.trial.FrozenTrial] = []
    agg = spec.agg_callable
    if agg is None:
        return [spec.make_trial(_design(s, spec), s.values) for s in usable]

    slots = spec.slots()
    if slots is None:
        left_out.add(INCOMPLETE, len(usable))
        return trials
    groups: dict[tuple, list[Sample]] = defaultdict(list)
    designs: dict[tuple, dict] = {}
    for s in usable:
        design = _design(s, spec)
        key = tuple(repr(v) for v in design.values())
        groups[key].append(s)
        designs[key] = design
    for key, members in groups.items():
        by_slot: dict[int, list[Sample]] = defaultdict(list)
        for s in members:
            i = _slot_of(s, spec, slots)
            if i is not None:
                by_slot[i].append(s)
        if len(by_slot) < len(slots) or any(len(v) != 1 for v in by_slot.values()):
            left_out.add(INCOMPLETE, len(members))
            continue
        # A sample at a repeat past the study's own is not part of its group.
        left_out.add(INCOMPLETE, len(members) - len(slots))
        group = [by_slot[i][0] for i in range(len(slots))]
        values = [agg([s.values[t] for s in group]) for t in range(len(spec.target_names))]
        trials.append(spec.make_trial(designs[key], values))
    return trials


def samples_of_result(res: Any, spec: SeedSpec, point_vars: Mapping[str, Any]) -> list[Sample]:
    """Every sample of *res* as a :class:`Sample`, with the result's constants filled in.

    Raises:
        ValueError: as ``OptunaResult._optuna_trials`` does.
    """
    trials = res._optuna_trials(  # noqa: SLF001 - the package seeds its own study
        True, list(spec.target_names), point_vars=point_vars
    )
    meta = {getattr(v, "name", None) for v in getattr(res.bench_cfg, "meta_vars", None) or []}
    meta.add("repeat")
    consts = {c[0].name: c[1] for c in res.bench_cfg.const_vars or []}
    out = []
    for t in trials:
        inputs = dict(consts)
        inputs.update({k: v for k, v in t.params.items() if k not in meta})
        out.append(Sample(inputs, int(t.params.get("repeat", 1)), list(t.values)))
    return out
