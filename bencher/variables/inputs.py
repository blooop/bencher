from __future__ import annotations

import logging
import warnings
from collections.abc import Mapping, Sequence
from copy import deepcopy
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Any, Self, overload

import numpy as np
import yaml
from param import Integer, Number, Selector

from bencher.variables.sweep_base import SUBSAMPLING_DIVISIONS_SAMPLES, SweepBase, shared_slots
from bencher.verdict import _POINTS_DIM

if TYPE_CHECKING:
    from collections.abc import Iterator

logger = logging.getLogger(__name__)


# Sentinel value used to indicate that the actual selectable values for a SweepSelector
# will be populated dynamically at runtime. Prefer using this constant instead of magic
# strings like "__initialising__".
class _DynamicValuesSentinel(str):
    __slots__ = ()

    def __new__(cls) -> Self:  # pragma: no cover - trivial
        return super().__new__(cls, "<dynamic values loading>")

    def __repr__(self) -> str:  # pragma: no cover - trivial
        return "LoadValuesDynamically"


LoadValuesDynamically = _DynamicValuesSentinel()


class SweepSelector(Selector, SweepBase):
    """A class representing a parameter sweep for selectable options.

    This class extends both Selector and SweepBase to provide parameter sweeping
    capabilities for categorical variables that have a predefined set of options.

    Attributes:
        units (str): The units of measurement for the parameter
        samples (int): The number of samples to take from the available options
    """

    __slots__ = shared_slots

    def __init__(
        self, units: str = "ul", samples: int | None = None, optimize: bool = True, **params: Any
    ) -> None:
        SweepBase.__init__(self)
        Selector.__init__(self, **params)

        self.units = units
        if samples is None:
            self.samples = len(self.objects)
        else:
            self.samples = samples
        self.optimize = optimize

    def values(self) -> list[Any] | np.ndarray:
        """Return all the values for the parameter sweep.

        Returns:
            list[Any] | np.ndarray: The parameter values to sweep through. The union is
            inherited from the base contract, which has to admit the numpy array
            ``FloatSweep.values`` returns; narrowing it would make that override an LSP
            violation.
        """
        return self.indices_to_samples(self.samples, self.objects)

    def _sweep_identity(self) -> tuple:
        """Include ``objects`` so changing the option set busts the cache.

        Each element is fingerprinted in one of two ways:

        * If it exposes ``__bencher_hash__`` (e.g. :class:`YamlSelection`),
          that hook is called — returning something cross-process stable.
          This is the required contract for arbitrary / user-defined types.
        * Otherwise we fall back to ``str(o)``.  This is safe for primitive
          option types (``str``, ``bool``, ``Enum``, numeric) whose ``__str__``
          is deterministic, but an object inheriting the default
          ``object.__str__`` will render as ``<Foo at 0x7f...>`` — a memory
          address that changes every process and would silently produce
          different cache keys on every run.  If you put custom instances in
          a :class:`SweepSelector`, either implement ``__bencher_hash__`` or
          a deterministic ``__str__``/``__repr__``.
        """

        def _obj_fingerprint(o: Any) -> Any:
            hook = getattr(o, "__bencher_hash__", None)
            if callable(hook):
                return hook()
            return str(o)

        objects = self.objects
        if isinstance(objects, dict):
            # Sort by key-string so semantically equal dicts with different
            # insertion orders produce the same fingerprint.
            items = sorted(
                ((str(k), _obj_fingerprint(v)) for k, v in objects.items()),
                key=lambda kv: kv[0],
            )
            obj_tuple = tuple(items)
        elif objects is not None:
            obj_tuple = tuple(_obj_fingerprint(o) for o in objects)
        else:
            obj_tuple = ()
        return (*super()._sweep_identity(), obj_tuple)

    # ------------------------------------------------------------------
    # Dynamic update helpers
    # ------------------------------------------------------------------
    def load_values_dynamically(
        self,
        new_objects: list[Any] | tuple[Any, ...],
        *,
        default: Any | None = None,
        keep_current_if_possible: bool = True,
        set_on_class: bool = True,
    ) -> None:
        """Dynamically update selectable objects for this sweep variable.

        See original implementation for detailed semantics. This refactored version
        delegates work to smaller helpers for clarity and easier testing.
        """
        new_list = list(new_objects)
        self._ensure_nonempty(new_list)
        candidate_default = self._choose_default(new_list, default, keep_current_if_possible)
        self._update_instance_objects(new_list)
        if set_on_class:
            self._sync_class_defaults(new_list, candidate_default)
        self._apply_owner_value(candidate_default)
        self.default = candidate_default  # type: ignore[attr-defined]

    # --- helper methods -------------------------------------------------
    def _ensure_nonempty(self, new_list: list[Any]) -> None:
        if not new_list:
            raise ValueError(
                "Parameter 'new_objects' passed to load_values_dynamically is empty. At least one object is required to dynamically load values."
            )

    def _choose_default(
        self,
        new_list: list[Any],
        explicit_default: Any | None,
        keep_current: bool,
    ) -> Any:
        current_value = getattr(self.owner, self.name) if getattr(self, "owner", None) else None
        if current_value is LoadValuesDynamically:
            current_value = None
        if explicit_default is not None:
            if explicit_default not in new_list:
                raise ValueError(
                    f"Provided default {explicit_default!r} is not in new options: {new_list}"
                )
            return explicit_default
        if keep_current and current_value in new_list:
            return current_value
        existing_default = getattr(self, "default", None)
        # Only reuse the previous default if we are allowed to preserve state
        if keep_current and existing_default in new_list:
            return existing_default  # type: ignore[attr-defined]
        return new_list[0]

    def _update_instance_objects(self, new_list: list[Any]) -> None:
        self.objects = new_list  # type: ignore[assignment]
        # Adjust samples if it was implicitly bound to the old list length.
        if isinstance(getattr(self, "samples", None), int) and (
            self.samples in (len(new_list), len(new_list) - 1)  # type: ignore[attr-defined]
        ):
            self.samples = len(new_list)  # type: ignore[attr-defined]

    def _sync_class_defaults(self, new_list: list[Any], candidate_default: Any) -> None:
        # `name is None` is checked alongside `owner is None` because both mean the same
        # thing here -- an unbound descriptor with no class entry to sync. param sets the
        # two together, so this adds no reachable path; it does stop `self.name` reaching
        # `getattr(param_container, self.name, None)` as `str | None`, where a None would
        # raise `TypeError: attribute name must be string` out of an except handler.
        if self.owner is None or self.name is None:
            return
        owner_cls = getattr(self.owner, "__class__", None)
        param_container = getattr(owner_cls, "param", None)
        cls_param = None
        if param_container is not None:
            try:
                cls_param = param_container[self.name]  # type: ignore[index]
            except (AttributeError, KeyError, TypeError):  # pragma: no cover - fallback path
                cls_param = getattr(param_container, self.name, None)
        if getattr(cls_param, "objects", None) is not None:
            cls_param.objects = list(new_list)
            if hasattr(cls_param, "default"):
                cls_param.default = candidate_default

    def _apply_owner_value(self, candidate_default: Any) -> None:
        if self.owner is None:
            return
        owner_param = getattr(self.owner, "param", None)
        if owner_param is None:
            return
        try:
            owner_param.update(**{self.name: candidate_default})
        except (ValueError, TypeError) as e:  # pragma: no cover - param validation edge case
            logger.warning(
                "Failed to update param '%s' with value %r: %s", self.name, candidate_default, e
            )


class BoolSweep(SweepSelector):
    """A class representing a parameter sweep for boolean values.

    This class extends SweepSelector to provide parameter sweeping capabilities
    specifically for boolean values (True and False).

    Attributes:
        units (str): The units of measurement for the parameter
        samples (int): The number of samples to take (typically 2 for booleans)
    """

    def __init__(
        self,
        units: str = "ul",
        samples: int | None = None,
        default: bool = True,
        optimize: bool = True,
        **params: Any,
    ) -> None:
        SweepSelector.__init__(
            self,
            units=units,
            samples=samples,
            optimize=optimize,
            default=default,
            objects=[True, False] if default else [False, True],
            **params,
        )


class StringSweep(SweepSelector):
    """A class representing a parameter sweep for string values.

    This class extends SweepSelector to provide parameter sweeping capabilities
    specifically for a list of string values.

    Attributes:
        units (str): The units of measurement for the parameter
        samples (int): The number of samples to take from the available strings
    """

    def __init__(
        self,
        string_list: list[str],
        units: str = "ul",
        samples: int | None = None,
        optimize: bool = True,
        **params: Any,
    ) -> None:
        SweepSelector.__init__(
            self,
            objects=string_list,
            instantiate=True,
            units=units,
            samples=samples,
            optimize=optimize,
            **params,
        )

    # Subclass retains no extra aliases; base class supplies deprecated wrappers

    # ------------------------------------------------------------------
    # Factory helpers
    # ------------------------------------------------------------------
    @classmethod
    def dynamic(
        cls,
        *,
        placeholder: str | None = None,
        units: str = "ul",
        doc: str | None = None,
        **params: Any,
    ) -> StringSweep:
        """Create a StringSweep intended for later population.

        Parameters
        ----------
        placeholder:
            Optional text to show before real values are loaded. Defaults to the
            sentinel's displayed text.
        units:
            Units label (optional, passed through).
        doc:
            Documentation string for the parameter.
        params:
            Additional param overrides.

        Returns:
        -------
        StringSweep
            A sweep with a single sentinel placeholder value.
        """
        ph = placeholder if placeholder is not None else str(LoadValuesDynamically)
        return cls([ph], units=units, doc=doc, **params)


class EnumSweep(SweepSelector):
    """A class representing a parameter sweep for enum values.

    This class extends SweepSelector to provide parameter sweeping capabilities
    specifically for enumeration types, supporting both enum types and lists of enum values.

    Attributes:
        units (str): The units of measurement for the parameter
        samples (int): The number of samples to take from the available enum values
    """

    __slots__ = shared_slots

    def __init__(
        self,
        enum_type: Enum | list[Enum],
        units: str = "ul",
        samples: int | None = None,
        optimize: bool = True,
        **params: Any,
    ) -> None:
        # The enum can either be an Enum type or a list of enums
        list_of_enums = isinstance(enum_type, list)
        selector_list = enum_type if list_of_enums else list(enum_type)
        SweepSelector.__init__(
            self,
            objects=selector_list,
            instantiate=True,
            units=units,
            samples=samples,
            optimize=optimize,
            **params,
        )
        if not list_of_enums:  # Grab the docs from the enum type def
            self.doc = enum_type.__doc__


def _make_hashable(value: Any) -> Any:
    """Create a deterministic, hashable representation of arbitrary YAML data."""
    if isinstance(value, np.ndarray):
        return _make_hashable(value.tolist())
    if isinstance(value, Mapping):
        return tuple((key, _make_hashable(val)) for key, val in value.items())
    if isinstance(value, set):
        return tuple(sorted(_make_hashable(val) for val in value))
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return tuple(_make_hashable(val) for val in value)
    return value


class YamlSelection(str):
    """String-like wrapper that keeps track of the underlying YAML value."""

    __slots__ = ("_value",)

    def __new__(cls, key: str, value: Any) -> Self:
        obj = super().__new__(cls, key)
        obj._value = value
        return obj

    def key(self) -> str:
        return str(self)

    def value(self) -> Any:
        return self._value

    def __repr__(self) -> str:
        return f"YamlSelection(key={self.key()!r}, value={self.value()!r})"

    def __eq__(self, other: object) -> bool:
        if isinstance(other, YamlSelection):
            return (self.key(), self.value()) == (other.key(), other.value())
        if isinstance(other, str):
            return self.key() == other
        return NotImplemented

    # Defining __eq__ makes Python set __hash__ to None; state that explicitly so the
    # class stays unhashable. __eq__ is not transitive (two selections with one key but
    # different values each equal that key, yet not each other), so any hash would make
    # set and dict membership depend on insertion order. A TypeError is the safer failure.
    __hash__ = None  # type: ignore[assignment]

    def __lt__(self, other: Any) -> bool:
        if isinstance(other, YamlSelection):
            return self.key() < other.key()
        if isinstance(other, str):
            return self.key() < other
        return NotImplemented

    def __iter__(self) -> Iterator[Any]:
        return iter((self.key(), self.value()))

    def __reduce__(self) -> tuple[type[YamlSelection], tuple[str, Any]]:
        return (YamlSelection, (self.key(), self.value()))

    def __bencher_hash__(self) -> tuple[str, Any]:
        return (self.key(), _make_hashable(self.value()))

    def as_tuple(self) -> tuple[str, Any]:
        return (self.key(), self.value())


class YamlSweep(SweepSelector):
    """Sweep over configurations stored in a YAML file.

    Loads the YAML mapping once during initialisation and exposes each
    top-level key as a sweep choice. Each sampled value is a
    :class:`YamlSelection` instance that exposes the underlying YAML
    content via the ``value`` attribute (and dict-like helpers).
    """

    __slots__ = [*shared_slots, "yaml_path", "_entries", "default_key"]
    # ``objects`` already carries the fingerprint of every YAML entry (via
    # :meth:`YamlSelection.__bencher_hash__`), so these internal fields are
    # redundant for cache identity.
    _sweep_hash_exclude = ("yaml_path", "_entries", "default_key")

    def __init__(
        self,
        yaml_path: str | Path,
        units: str = "ul",
        samples: int | None = None,
        default_key: str | None = None,
        optimize: bool = True,
        **params: Any,
    ) -> None:
        path = Path(yaml_path)
        if not path.exists():
            raise FileNotFoundError(f"YamlSweep could not find yaml file at {path}")

        entries = self._load_yaml(path)
        if not isinstance(entries, Mapping):
            # ValueError, not TypeError: this is the documented contract exercised by
            # test_yaml_sweep_requires_mapping, and matches the other YamlSweep raises.
            raise ValueError(  # noqa: TRY004
                "YamlSweep requires the YAML file to contain a mapping at the top level"
            )

        entries = dict(entries)

        if len(entries) == 0:
            raise ValueError("YamlSweep requires at least one top-level key in the YAML file")

        if samples is not None and samples <= 0:
            raise ValueError("samples must be greater than 0")

        if default_key is None:
            default_key = next(iter(entries))
        elif default_key not in entries:
            raise ValueError(f"Default key '{default_key}' not found in {path}")

        selection_entries = {key: YamlSelection(key, value) for key, value in entries.items()}
        default_value = selection_entries[default_key]

        self.yaml_path = str(path)
        self._entries = selection_entries
        self.default_key = default_key

        SweepSelector.__init__(
            self,
            objects=selection_entries,
            instantiate=False,
            units=units,
            samples=samples,
            optimize=optimize,
            default=default_value,
            **params,
        )

    @staticmethod
    def _load_yaml(path: Path) -> Any:
        with path.open("r", encoding="utf-8") as stream:
            data = yaml.safe_load(stream)
        return data if data is not None else {}

    def keys(self) -> list[str]:
        key_list = list(self._entries.keys())
        return self.indices_to_samples(self.samples, key_list)

    def items(self) -> list[tuple[str, Any]]:
        selected_keys = self.keys()
        return [(key, self._entries[key].value()) for key in selected_keys]

    def values(self) -> list[Any]:
        selected_keys = self.keys()
        return [self._entries[key] for key in selected_keys]

    def key_for_value(self, value: Any) -> str | None:
        if isinstance(value, YamlSelection):
            return value.key()
        if isinstance(value, str) and value in self._entries:
            return value
        for key, selection in self._entries.items():
            selection_value = selection.value()
            if selection_value is value:
                return key
            if selection_value == value:
                return key
        return None


_POINT_SCALAR_TYPES = (bool, int, float, str, Enum)


def _point_value(key: str, value: Any) -> Any:
    """Return *value* as a plain Python scalar, or raise for a value that is not one.

    A numpy scalar becomes its Python twin, so ``np.float64(0.1)`` and ``0.1`` give
    one label and one cache key.
    """
    if isinstance(value, np.generic):
        value = value.item()
    if not isinstance(value, _POINT_SCALAR_TYPES):
        raise TypeError(
            f"Point value for '{key}' must be a scalar (int, float, bool, str or enum), "
            f"got {type(value).__name__}: {value!r}"
        )
    return value


class _SweepPoint(str):
    """One point of a :class:`PointsSweep`.

    The string is the label of the point, built from its inputs sorted by name
    (``"a=0.1, b=2"``); it is the coordinate of the point on the ``point`` dim. The
    label, the equality of two points and the hash depend only on the inputs, not on
    the key order of the dict: compare, history and regression detection pair points
    by label. :attr:`inputs` holds the real inputs in the caller's key order, and the
    worker receives them as kwargs.
    """

    __slots__ = ("_inputs",)

    def __new__(cls, inputs: Mapping[str, Any]) -> Self:
        clean = {str(k): _point_value(str(k), v) for k, v in inputs.items()}
        # repr keeps the label exact and unique: every digit of a float, and quotes on
        # a string, so "1" and 1 are two points. A cell label shows this text as is.
        label = ", ".join(
            f"{k}={type(v).__name__}.{v.name}" if isinstance(v, Enum) else f"{k}={v!r}"
            for k, v in sorted(clean.items())
        )
        obj = super().__new__(cls, label)
        obj._inputs = clean
        return obj

    @property
    def inputs(self) -> dict[str, Any]:
        """The real inputs of this point, as a new dict."""
        return dict(self._inputs)

    def __repr__(self) -> str:
        return f"_SweepPoint({self._inputs!r})"

    def __reduce__(self) -> tuple[type[_SweepPoint], tuple[dict[str, Any]]]:
        return (_SweepPoint, (self._inputs,))

    def __bencher_hash__(self) -> Any:
        return _make_hashable(dict(sorted(self._inputs.items())))


# Dims and inputs that bencher adds to every sweep; a points sweep may not use the names.
_BUILT_IN_DIMS = frozenset({"repeat", "over_time", "time_event"})


class PointsSweep(SweepSelector):
    """Sweep over points that the caller chooses, instead of a grid.

    Each point is a dict of real inputs, for example
    ``bn.PointsSweep([{"a": 0.1, "b": 2}, {"a": 0.4, "b": 3}])``. The sweep is one
    dimension (``point`` by default) whose coordinate is a label per point. The real
    inputs are extra coordinates along that dimension, so ``res.to_xarray()["a"]`` gives
    the value of ``a`` for each point. The worker receives the real inputs, and the
    sample cache is keyed on them, so two points sweeps share the points they have in
    common. A grid shares entries with a points sweep only when the grid gives the worker
    Python scalars (``bn.sweep("a", [0.1])``, an ``IntSweep``, ``StringSweep`` or
    ``BoolSweep``). A ``FloatSweep`` grid from bounds gives numpy floats, which key apart.

    Rules: every point has the same keys; a duplicate point raises (use ``repeats``);
    values are scalars (numpy scalars are converted). A points sweep is never thinned
    by ``samples_per_var`` or ``subsampling_divisions`` and is not an ``optimize``
    search variable.
    """

    __slots__ = [*shared_slots, "_point_units"]
    # Units label the coordinates; they do not change which points run.
    _sweep_hash_exclude = ("_point_units",)

    def __init__(
        self,
        points: Sequence[Mapping[str, Any]],
        *,
        name: str = _POINTS_DIM,
        **params: Any,
    ) -> None:
        if isinstance(points, Mapping) or not isinstance(points, Sequence):
            raise TypeError("PointsSweep needs a list of dicts, one dict per point")
        if len(points) == 0:
            raise ValueError("PointsSweep needs at least one point")
        for p in points:
            if not isinstance(p, Mapping) or len(p) == 0:
                raise TypeError(f"Each point must be a non-empty dict of inputs, got {p!r}")
            for k in p:
                if not isinstance(k, str):
                    raise TypeError(
                        f"Point key {k!r} is a {type(k).__name__}; each key must be a str"
                    )
        if name in _BUILT_IN_DIMS:
            raise ValueError(
                f"'{name}' is a built-in dim name of bencher; give the points sweep another name"
            )
        if "samples" in params:
            raise ValueError(
                "PointsSweep takes no samples: it runs every point; pass fewer points instead"
            )
        keys = [str(k) for k in points[0]]
        if name in keys:
            raise ValueError(f"A point key may not equal the sweep name '{name}'")
        pts = []
        for i, p in enumerate(points):
            if sorted(str(k) for k in p) != sorted(keys):
                raise ValueError(
                    f"Every point needs the same keys: point 0 has {keys}, "
                    f"point {i} has {[str(k) for k in p]}"
                )
            # The first point fixes the key order of the real inputs (coordinates and
            # table columns); the label sorts the keys, so it ignores this order.
            pts.append(_SweepPoint({k: p[k] for k in keys}))
        seen: set[str] = set()
        for i, q in enumerate(pts):
            if q in seen:
                raise ValueError(
                    f"Point {i} ({q}) is a duplicate; use repeats to measure a point more than once"
                )
            seen.add(q)
        SweepSelector.__init__(
            self,
            objects=pts,
            instantiate=False,
            optimize=False,
            default=pts[0],
            **params,
        )
        self.name = name
        # Units of each real input, filled from the worker class by plot_sweep.
        self._point_units: dict[str, str] = {}

    def with_samples(self, samples: int) -> PointsSweep:  # noqa: ARG002
        """Return an unchanged copy: the caller chose every point, so none is dropped."""
        return deepcopy(self)

    def with_subsampling_divisions(
        self,
        subsampling_divisions: int = 1,  # noqa: ARG002
        max_subsampling_divisions: int = 12,  # noqa: ARG002
    ) -> PointsSweep:
        """Return an unchanged copy: the caller chose every point, so none is dropped."""
        return deepcopy(self)


def _point_keys(ps: PointsSweep) -> list[str]:
    """Names of the real inputs that each point of *ps* sets."""
    return list(ps.objects[0].inputs)


def _point_coords(ps: PointsSweep) -> dict[str, list[Any]]:
    """Value of each real input for each point of *ps*, in point order."""
    pts = ps.values()
    return {k: [q.inputs[k] for q in pts] for k in _point_keys(ps)}


def _point_units(ps: PointsSweep) -> dict[str, str]:
    """Units of each real input of *ps*: the dict that the sweep fills from the worker."""
    return ps._point_units  # noqa: SLF001 - the helpers of the points sweep live here


class IntSweep(Integer, SweepBase):
    """A class representing a parameter sweep for integer values.

    This class extends both Integer and SweepBase to provide parameter sweeping capabilities
    specifically for integer values within specified bounds or with custom sample values.

    Attributes:
        units (str): The units of measurement for the parameter
        samples (int): The number of samples to take from the range
        sample_values (list[int], optional): Specific integer values to use as samples instead of
            generating them from bounds. If provided, overrides the samples parameter.
    """

    __slots__ = [*shared_slots, "sample_values"]

    def __init__(
        self,
        units: str = "ul",
        samples: int | None = None,
        sample_values: list[int] | None = None,
        optimize: bool = True,
        **params: Any,
    ) -> None:
        SweepBase.__init__(self)
        # Redirect bounds -> softbounds so param doesn't hard-enforce them
        user_bounds = params.pop("bounds", None)
        if user_bounds is not None:
            params["softbounds"] = (int(user_bounds[0]), int(user_bounds[1]))
        Integer.__init__(self, **params)

        self.units = units
        self.optimize = optimize

        if sample_values is None:
            if samples is None:
                if self.sweep_bounds is None:
                    raise RuntimeError("You must define bounds for integer types")
                self.samples = int(1 + self.sweep_bounds[1] - self.sweep_bounds[0])
            else:
                self.samples = samples
            self.sample_values = None
        else:
            self.sample_values = [int(v) for v in sample_values]
            self.samples = len(self.sample_values)
            if "default" not in params:
                self.default = self.sample_values[0]

    def _coerce_bound(self, value: float) -> int:
        return int(value)

    def _sweep_identity(self) -> tuple:
        """Include bounds and sample_values so a reshaped sweep busts the cache."""
        sample_values = tuple(self.sample_values) if self.sample_values is not None else None
        return (*super()._sweep_identity(), self.sweep_bounds, sample_values)

    def values(self) -> list[int]:
        """Return all the values for the parameter sweep.

        If sample_values is provided, returns those values. Otherwise generates values
        within the specified bounds.

        Returns:
            list[int]: A list of integer values to sweep through
        """
        sample_values = (
            self.sample_values
            if self.sample_values is not None
            else list(range(int(self.sweep_bounds[0]), int(self.sweep_bounds[1] + 1)))
        )

        return self.indices_to_samples(self.samples, sample_values)

    # These are copies of param.Integer validation that also allow numpy int types.
    def _validate_value(self, value: Any, allow_None: bool) -> None:  # noqa: N803 - mirrors param.Integer's signature
        if callable(value):
            return

        if allow_None and value is None:
            return

        if not isinstance(value, (int, np.integer)):
            # ValueError, not TypeError: mirrors param.Integer._validate_value so that
            # IntSweep validation stays indistinguishable from the param base class.
            raise ValueError(  # noqa: TRY004
                f"Integer parameter {self.name!r} must be an integer, not type {type(value)!r}."
            )

    # These are copies of param.Integer validation that also allow numpy int types.
    def _validate_step(self, val: Any, step: Any) -> None:  # noqa: ARG002 - mirrors param.Integer's signature
        if step is not None and not isinstance(step, (int, np.integer)):
            raise ValueError(f"Step can only be None or an integer value, not type {type(step)!r}")


class FloatSweep(Number, SweepBase):
    """A class representing a parameter sweep for floating point values.

    This class extends both Number and SweepBase to provide parameter sweeping capabilities
    specifically for floating point values within specified bounds or with custom sample values.

    Attributes:
        units (str): The units of measurement for the parameter
        samples (int): The number of samples to take from the range
        sample_values (list[float], optional): Specific float values to use as samples instead of
            generating them from bounds. If provided, overrides the samples parameter.
        step (float, optional): Step size between samples when generating values from bounds
    """

    __slots__ = [*shared_slots, "sample_values"]

    def __init__(
        self,
        units: str = "ul",
        samples: int = 10,
        sample_values: list[float] | None = None,
        step: float | None = None,
        optimize: bool = True,
        **params: Any,
    ) -> None:
        SweepBase.__init__(self)
        # Redirect bounds -> softbounds so param doesn't hard-enforce them
        user_bounds = params.pop("bounds", None)
        if user_bounds is not None:
            params["softbounds"] = (float(user_bounds[0]), float(user_bounds[1]))
        Number.__init__(self, step=step, **params)

        self.units = units
        self.optimize = optimize

        self.sample_values = (
            [float(v) for v in sample_values] if sample_values is not None else None
        )

        if sample_values is None:
            self.samples = samples
        else:
            self.samples = len(self.sample_values)
            if "default" not in params:
                self.default = self.sample_values[0]

    def _coerce_bound(self, value: float) -> float:
        return float(value)

    def _sweep_identity(self) -> tuple:
        """Include bounds, sample_values, and step so a reshaped sweep busts the cache."""
        sample_values = tuple(self.sample_values) if self.sample_values is not None else None
        return (*super()._sweep_identity(), self.sweep_bounds, sample_values, self.step)

    def values(self) -> list[float] | np.ndarray:
        """Return all the values for the parameter sweep.

        If sample_values is provided, returns those values. Otherwise generates values
        within the specified bounds, either using linspace (when step is None) or arange.

        Returns:
            list[float] | np.ndarray: The values to sweep through -- a list only when
            they came from ``sample_values``; the generated paths return the numpy array
            from ``linspace``/``arange`` directly. Deliberately not coerced with
            ``list(...)``: the array flows into hashing and dataset construction, so
            changing its runtime type is a behaviour change, not an annotation fix.
        """
        samps = self.samples
        if self.sample_values is None:
            if self.sweep_bounds is None:
                raise RuntimeError(
                    "FloatSweep requires bounds or sample_values. "
                    "Use FloatSweep(bounds=[lo, hi]) or "
                    "FloatSweep(sample_values=[...])."
                )
            lo, hi = self.sweep_bounds[0], self.sweep_bounds[1]
            # A zero-width range has one distinct value.  Neither generator gives
            # that: linspace would return `samps` copies of it, and arange an
            # empty array.
            if lo == hi:
                return np.array([float(lo)])
            if self.step is None:
                return np.linspace(lo, hi, samps)

            return np.arange(lo, hi, self.step, dtype=float)
        return self.sample_values


def box(name: str, center: float, width: float) -> FloatSweep:
    """Create a FloatSweep parameter centered around a value with a given width.

    This is a convenience function to create a bounded FloatSweep parameter with
    bounds centered on a specific value, extending by the width in both directions.

    Args:
        name (str): The name of the parameter
        center (float): The center value of the parameter
        width (float): The distance from the center to the bounds in both directions

    Returns:
        FloatSweep: A FloatSweep parameter with the specified name, default, and bounds
    """
    var = FloatSweep(default=center, bounds=(center - width, center + width))
    var.name = name
    return var


# The return type is decided entirely by the type of `name`, and the flat
# `dict[str, Any] | SweepBase` annotation threw that correlation away: every caller
# passing a literal string still got the union back, so `"max_level" not in cfg` was
# not a legal expression on a value that is always a dict. The overloads state the
# rule that the body has always followed; the runtime behaviour is unchanged.
@overload
def sweep(
    name: str,
    values: list[Any] | None = None,
    *,
    samples: int | None = None,
    bounds: tuple[float, float] | None = None,
    max_subsampling_divisions: int | None = None,
    max_level: int | None = None,
) -> dict[str, Any]: ...


@overload
def sweep(
    name: SweepBase,
    values: list[Any] | None = None,
    *,
    samples: int | None = None,
    bounds: tuple[float, float] | None = None,
    max_subsampling_divisions: int | None = None,
    max_level: int | None = None,
) -> SweepBase: ...


def sweep(
    name: str | SweepBase,
    values: list[Any] | None = None,
    *,
    samples: int | None = None,
    bounds: tuple[float, float] | None = None,
    max_subsampling_divisions: int | None = None,
    max_level: int | None = None,
) -> dict[str, Any] | SweepBase:
    """Create a parameter specification for use in plot_sweep input_vars.

    Accepts either a string parameter name (returns a dict for deferred lookup)
    or a SweepBase parameter object (returns a configured sweep directly).

    Examples::

        bn.sweep("theta", [0, 0.5, 1.0])                  # explicit values
        bn.sweep("theta", samples=5)                        # override sample count
        bn.sweep("theta", bounds=(0, 1))                    # override range
        bn.sweep("theta", bounds=(0, 1), samples=10)        # override range + count
        bn.sweep(Cfg.param.theta, bounds=(0, 1), samples=5) # SweepBase object

    Args:
        name: The parameter name (str) or a param object (e.g. ``Cfg.param.theta``).
        values: A list of values for the parameter.
        samples: The number of samples. Must be > 0 if provided.
        bounds: ``(low, high)`` tuple to override the sweep range.
        max_subsampling_divisions: The maximum subsampling_divisions. Must be > 0 if provided.
        max_level: Deprecated alias for ``max_subsampling_divisions``.

    Returns:
        dict[str, Any] | SweepBase: A parameter dict (for string names) or configured sweep object.
    """
    if max_level is not None:
        if max_subsampling_divisions is not None:
            raise TypeError(
                "Cannot pass both 'max_level' and 'max_subsampling_divisions'; use 'max_subsampling_divisions' only."
            )
        warnings.warn(
            "The 'max_level' parameter is deprecated; use 'max_subsampling_divisions' instead.",
            DeprecationWarning,
            stacklevel=2,
        )
        max_subsampling_divisions = max_level

    if max_subsampling_divisions is not None and max_subsampling_divisions <= 0:
        raise ValueError("max_subsampling_divisions must be greater than 0")

    if samples is not None and samples <= 0:
        raise ValueError("samples must be greater than 0")

    if values is not None and (bounds is not None or samples is not None):
        raise ValueError(
            "Cannot combine 'values' with 'bounds' or 'samples'. "
            "Use values alone, or bounds/samples together."
        )

    # Validate the range here rather than leaving it to resolution time: for the
    # deferred string form that is mid-run, long after the spec was declared.
    if bounds is not None and bounds[0] > bounds[1]:
        raise ValueError(f"bounds low must not exceed high, got bounds={tuple(bounds)}")

    # If a SweepBase param object is passed, delegate to its methods directly
    if isinstance(name, SweepBase):
        if max_subsampling_divisions is not None:
            raise ValueError(
                "max_subsampling_divisions is not supported when passing a SweepBase object to sweep(). "
                "Use the string-based API instead: sweep('param_name', max_subsampling_divisions=N)"
            )
        if values is not None:
            return name.with_sample_values(values)
        if bounds is not None:
            return name.with_bounds(bounds[0], bounds[1], samples)
        if samples is not None:
            return name.with_samples(samples)
        return deepcopy(name)

    return {
        "name": name,
        "values": values,
        "max_subsampling_divisions": max_subsampling_divisions,
        "samples": samples,
        "bounds": bounds,
    }


def p(
    name: str | SweepBase,
    values: list[Any] | None = None,
    *,
    samples: int | None = None,
    bounds: tuple[float, float] | None = None,
    max_subsampling_divisions: int | None = None,
) -> dict[str, Any] | SweepBase:
    """Deprecated: use ``bn.sweep()`` instead."""
    warnings.warn("bn.p() is deprecated, use bn.sweep() instead", DeprecationWarning, stacklevel=2)
    return sweep(
        name,
        values,
        samples=samples,
        bounds=bounds,
        max_subsampling_divisions=max_subsampling_divisions,
    )


def with_subsampling_divisions(arr: list, subsampling_divisions: int) -> list:
    """Apply subsampling_divisions-based sampling to a list of values.

    Uses the same subsampling_divisions→sample-count table as SweepBase.with_subsampling_divisions and picks
    evenly spaced items from *arr* by index.

    Args:
        arr (list): list of values to sample from
        subsampling_divisions (int): The sampling subsampling_divisions to apply (higher subsampling_divisions provides more samples)

    Returns:
        list: The subsampling_divisions-sampled values
    """
    return SweepBase.indices_to_samples(
        None, subsampling_divisions_samples(subsampling_divisions), list(arr)
    )


def subsampling_divisions_samples(subsampling_divisions: int) -> int:
    """How many samples *subsampling_divisions* asks for, clamped to the table.

    Raises:
        ValueError: if *subsampling_divisions* is below 1.
    """
    if subsampling_divisions < 1:
        raise ValueError(f"subsampling_divisions must be >= 1, got {subsampling_divisions}")
    max_index = len(SUBSAMPLING_DIVISIONS_SAMPLES) - 1
    return SUBSAMPLING_DIVISIONS_SAMPLES[min(max_index, subsampling_divisions)]


def leading_subsampling_divisions(arr: list, subsampling_divisions: int) -> list:
    """The *first* values of *arr* at the sample count *subsampling_divisions* asks for.

    The counterpart to :func:`with_subsampling_divisions` for a dimension whose values
    are interchangeable rather than spanning a range. Spreading the picks over the
    whole extent is what a swept variable wants, because its endpoints mean something;
    for repeats it only ties the render to the last repeat measured, when the leading
    ones are the ones a partial or resumed sweep already has.

    Args:
        arr (list): list of values to take from
        subsampling_divisions (int): The sampling subsampling_divisions to apply

    Returns:
        list: the leading values of *arr*
    """
    return list(arr)[: subsampling_divisions_samples(subsampling_divisions)]


def with_level(arr: list, level: int) -> list:
    """Deprecated: use :func:`with_subsampling_divisions` instead."""
    warnings.warn(
        "'with_level' is deprecated; use 'with_subsampling_divisions' instead.",
        DeprecationWarning,
        stacklevel=2,
    )
    return with_subsampling_divisions(arr, subsampling_divisions=level)
