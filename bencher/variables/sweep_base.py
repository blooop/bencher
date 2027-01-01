from __future__ import annotations

import warnings
from copy import deepcopy
from typing import Any

import numpy as np
import param
from param import Parameterized

from bencher.optional_deps import hv, pn
from bencher.utils import hash_sha1

# slots that are shared across all Sweep classes
# param and slots don't work easily with multiple inheritance so define here
shared_slots = ["units", "samples", "optimize"]

# Mapping from subsampling_divisions index to number of samples per variable.
# Subsampling Divisions 0 means "use the variable's own samples setting".
# Subsampling Divisions 1-13 produce geometrically increasing sample counts:
#   subsampling_divisions 1 →  1,  subsampling_divisions 2 →  2,  subsampling_divisions 3 →  3,  subsampling_divisions 4 →  5,
#   subsampling_divisions 5 →  9,  subsampling_divisions 6 → 17,  subsampling_divisions 7 → 33,  subsampling_divisions 8 → 65,
#   subsampling_divisions 9 → 129, subsampling_divisions 10 → 257, subsampling_divisions 11 → 513, subsampling_divisions 12 → 1025, subsampling_divisions 13 → 2049
SUBSAMPLING_DIVISIONS_SAMPLES = [0, 1, 2, 3, 5, 9, 17, 33, 65, 129, 257, 513, 1025, 2049]


def __getattr__(name: str) -> list[int]:
    if name == "LEVEL_SAMPLES":
        warnings.warn(
            "'LEVEL_SAMPLES' is deprecated; use 'SUBSAMPLING_DIVISIONS_SAMPLES' instead.",
            DeprecationWarning,
            stacklevel=2,
        )
        return SUBSAMPLING_DIVISIONS_SAMPLES
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _slot_or_none(v: param.Parameter, slot: str) -> Any:
    """Return the value of a param slot of a variable, or None when it is not set.

    A variable that gets its name outside a class (``over_time``, a points sweep, ``box``)
    has no class to inherit a slot from, so a slot that its constructor did not receive
    stays unset. To read it gives param's ``Undefined`` marker up to param 2.5 and raises
    AttributeError from param 2.6, where a copy or an unpickled variable can still hold
    the marker.
    """
    value = getattr(v, slot, None)
    # By type, not identity: up to param 2.3 a copy holds its own instance of the marker.
    return None if isinstance(value, type(param.Undefined)) else value


def variable_doc(v: param.Parameter) -> str | None:
    """Return the doc of a variable, or None when it has none."""
    return _slot_or_none(v, "doc")


def describe_variable(
    v: Parameterized, include_samples: bool, value: Any | None = None
) -> list[str]:
    """Generate a string description of a variable.

    Args:
        v (param.Parameterized): parameter to describe
        include_samples (bool): Include a description of the samples
        value (Any | None): The current value of the variable, shown when not None

    Returns:
        str: String description of the variable
    """
    indent = "    "
    sampling_str = []
    sampling_str.append(f"{v.name}:")
    if include_samples:
        sampling_str.append(f"{indent}number of samples: {len(v.values())}")
        sampling_str.append(f"{indent}sample values: {[str(v) for v in v.values()]}")

    if value is not None:
        sampling_str.append(f"{indent}value: {value}")
    if hasattr(v, "units") and v.units != "ul" and len(v.units) > 0:
        sampling_str.append(f"{indent}units: [{v.units}]")
    doc = variable_doc(v)
    if doc is not None:
        sampling_str.append(f"{indent}docs: {doc}")
    for i in range(len(sampling_str)):
        sampling_str[i] = f"{indent}{sampling_str[i]}"
    return sampling_str


class SweepBase(param.Parameter):
    @property
    def sweep_bounds(self) -> tuple | None:
        """Return the sweep range (low, high).

        FloatSweep/IntSweep store user-supplied bounds as param softbounds
        (not hard bounds) so that values outside the range are not rejected.
        This property provides a single access point.
        """
        sb = _slot_or_none(self, "softbounds")
        if sb is not None:
            return tuple(sb)
        b = _slot_or_none(self, "bounds")
        if b is not None:
            return tuple(b)
        return None

    def values(
        self,
    ) -> list[Any] | np.ndarray:
        """Generate sample values from the parameter's bounds and sample number.

        All sweep classes must implement this method.

        Returns:
            list[Any] | np.ndarray: The samples from the variable. The numpy arm is not
            optional politeness -- ``FloatSweep.values`` returns the array from
            ``linspace``/``arange`` directly, so declaring ``list[Any]`` here would make
            that override an LSP violation.
        """
        raise NotImplementedError

    # Slots deliberately omitted from the identity tuple.  Subclasses may
    # extend this via their own ``_sweep_hash_exclude`` attribute; the
    # slot-coverage test walks the MRO and unions them all.  A slot is
    # considered properly declared if it either appears in
    # :meth:`_sweep_identity` (changing it changes the hash) OR is listed
    # in ``_sweep_hash_exclude`` on some ancestor.
    _sweep_hash_exclude: tuple[str, ...] = ("optimize",)

    def _sweep_identity(self) -> tuple:
        """Return the tuple of values that identifies this sweep for the caches.

        The tuple keys the benchmark-level and over_time history caches.

        Subclasses MUST override and call ``super()._sweep_identity() + (...)``
        to append any shape-affecting fields: bounds, sample_values, step,
        ``objects``, etc.  Any field that changes the set of sampled values
        or the coordinate labels of the resulting xarray must contribute
        here, otherwise the benchmark-level cache and over_time history
        will silently serve stale data for a reshaped sweep.

        The class name is included so that different Sweep subclasses with
        the same identity tuple do not collide.  The variable *name* is also
        included: the stored history keys its dims/coords by name, so two
        same-shaped sweeps with different names are different experiments —
        without the name in the key, renaming an input var would silently
        concat a fresh dataset against history whose dimension no longer
        exists, broadcasting both dims and fabricating never-measured points.

        Note: the sample cache is keyed solely by concrete input values
        (see :class:`bencher.worker_job.WorkerJob`) and is unaffected by
        this hash, so widening a sweep range still reuses per-sample cache
        entries for overlapping inputs.
        """
        return (type(self).__name__, self.name, self.units, self.samples)

    def hash_persistent(self) -> str:
        """Deterministic hash based on :meth:`_sweep_identity`.

        Avoids Python's per-process hash randomisation so two Bench runs
        (or two processes) compute identical cache keys for equivalent
        sweeps.
        """
        return hash_sha1(self._sweep_identity())

    def sampling_str(self) -> str:
        """Generate a string representation of the sampling procedure."""
        samples = self.values()
        object_str = ",".join([str(i) for i in samples])
        return f"Taking {len(samples)} samples from {self.name} with values: [{object_str}]"

    def as_slider(self) -> pn.widgets.slider.DiscreteSlider:
        """Return the range of values of this sweep variable as a panel slider.

        Returns:
            pn.widgets.slider.DiscreteSlider: A panel slider with the values() of the sweep variable
        """
        return pn.widgets.slider.DiscreteSlider(label=self.name, options=list(self.values()))

    def as_dim(self, compute_values: bool = False) -> hv.Dimension:
        """Turn this sweep variable into a holoviews dimension.

        Args:
            compute_values (bool): Give the dimension explicit ``values`` instead of a
                ``range`` when the sweep has bounds.

        Returns:
            hv.Dimension: The dimension for this sweep variable.
        """
        name_tuple = (self.name, self.name)

        params = {}
        if self.sweep_bounds is not None:
            if compute_values:
                params["values"] = self.values()
            else:
                params["range"] = tuple(self.sweep_bounds)
                params["default"] = _slot_or_none(self, "default")

        else:
            params["values"] = self.values()
            params["default"] = _slot_or_none(self, "default")

        if hasattr(type(self), "step"):
            params["step"] = _slot_or_none(self, "step")

        # TODO: investigate why passing the units as the dimension's unit stopped
        # working after a holoviews update.

        return hv.Dimension(name_tuple, **params)

    def indices_to_samples(self, desires_num_samples: int, sample_values: list) -> list:
        indices = [
            int(i) for i in np.linspace(0, len(sample_values) - 1, desires_num_samples, dtype=int)
        ]

        if len(indices) > len(sample_values):
            return sample_values

        return [sample_values[i] for i in indices]

    def with_samples(self, samples: int) -> SweepBase:
        output = deepcopy(self)
        # TODO: set up class properly. Slightly complicated due to slots
        output.samples = samples
        if hasattr(type(output), "step"):
            # TODO: clearing step here is a workaround; fix it properly.
            output.step = None
        return output

    def _coerce_bound(self, value: float) -> float:
        """Override in subclasses to coerce bound values to the correct type."""
        return value

    def with_bounds(self, low: float, high: float, samples: int | None = None) -> SweepBase:
        """Create a copy with overridden sweep bounds (and optionally sample count).

        Args:
            low: Lower bound of the sweep range.
            high: Upper bound of the sweep range.
            samples: Number of samples.  When *None* the existing sample count is kept.

        Returns:
            SweepBase: A new sweep with the specified bounds.

        A zero-width range (*low* == *high*) is legal and yields a single sample at
        that value, so a caller whose range is computed at run time does not need to
        switch representation when it collapses.  Switching to ``sample_values``
        would change the sweep's identity tuple and silently move the benchmark to
        a different cache and history series.

        Raises:
            ValueError: If *low* > *high*, if *samples* > 1 is requested for a
                zero-width range, or the sweep has no bounds attributes.
        """
        if low > high:
            raise ValueError(f"low must not exceed high, got low={low}, high={high}")
        if low == high and samples is not None and samples > 1:
            raise ValueError(
                f"samples={samples} was requested for the zero-width range "
                f"[{low}, {high}], which has exactly one distinct value. Pass "
                f"samples=1 or omit it."
            )
        low, high = self._coerce_bound(low), self._coerce_bound(high)
        output = deepcopy(self)
        # Ask the class, not the instance: param 2.6 hides an unset slot of a variable
        # that has a name but no class.
        if hasattr(type(output), "softbounds"):
            output.softbounds = (low, high)
        elif hasattr(type(output), "bounds"):
            output.bounds = (low, high)
        else:
            raise ValueError(
                f"{type(self).__name__} has neither 'softbounds' nor 'bounds'; "
                "with_bounds() cannot override the range"
            )
        if samples is not None:
            output.samples = samples
        if hasattr(type(output), "step"):
            output.step = None
        return output

    def with_sample_values(self, sample_values: list) -> SweepBase:
        output = deepcopy(self)
        # TODO: set up class properly. Slightly complicated due to slots
        try:
            output.sample_values = sample_values
        except AttributeError:
            output.objects = sample_values
        output.samples = len(sample_values)
        return output

    def __call__(
        self,
        values: list | None = None,
        *,
        samples: int | None = None,
        bounds: tuple[float, float] | None = None,
    ) -> SweepBase:
        """Shorthand for creating a sweep with specific values, sample count, or bounds.

        Usage::

            Cfg.param.theta([0, 0.5, 1.0])            # explicit values
            Cfg.param.theta(samples=5)                  # override sample count
            Cfg.param.theta(bounds=(0, 1))              # override range
            Cfg.param.theta(bounds=(0, 1), samples=10)  # override range and count

        Args:
            values: Explicit list of values to sweep through.
            samples: Number of samples to take from the sweep range.
            bounds: ``(low, high)`` tuple to override the sweep range.

        Returns:
            SweepBase: A copy of this sweep with the specified configuration.
        """
        if values is not None and (bounds is not None or samples is not None):
            raise ValueError(
                "Cannot combine 'values' with 'bounds' or 'samples'. "
                "Use values alone, or bounds/samples together."
            )
        if values is not None:
            return self.with_sample_values(values)
        if bounds is not None:
            return self.with_bounds(bounds[0], bounds[1], samples)
        if samples is not None:
            return self.with_samples(samples)
        return deepcopy(self)

    def with_const(self, const_value: Any) -> tuple[SweepBase, Any]:
        """Create a new instance of SweepBase with a constant value.

        Args:
            const_value (Any): The constant value to be associated with the new instance.

        Returns:
            tuple[SweepBase, Any]: A tuple containing the new instance of SweepBase and the constant value.
        """
        return (deepcopy(self), const_value)

    def with_subsampling_divisions(
        self, subsampling_divisions: int = 1, max_subsampling_divisions: int = 12
    ) -> SweepBase:
        if subsampling_divisions < 1:
            raise ValueError(f"subsampling_divisions must be >= 1, got {subsampling_divisions}")
        # TODO: work out if the order can be returned in subsampling_divisions order always
        sampled = self.with_samples(
            SUBSAMPLING_DIVISIONS_SAMPLES[min(max_subsampling_divisions, subsampling_divisions)]
        )
        # list() is required because SweepSelector.values() may return a param
        # ListProxy that holds a circular reference back to the original parameter
        # via ListProxy._parameter, which breaks pickle (and therefore multiprocessing).
        return self.with_sample_values(list(sampled.values()))

    def with_level(self, level: int = 1, max_level: int = 12) -> SweepBase:
        """Use :meth:`with_subsampling_divisions` instead; this alias is deprecated."""
        warnings.warn(
            "'with_level' is deprecated; use 'with_subsampling_divisions' instead.",
            DeprecationWarning,
            stacklevel=2,
        )
        return self.with_subsampling_divisions(
            subsampling_divisions=level, max_subsampling_divisions=max_level
        )
