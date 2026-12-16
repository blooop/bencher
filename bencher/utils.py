from __future__ import annotations

import hashlib
import logging
import math
import re
import shutil
import subprocess
import tempfile
from collections import namedtuple
from colorsys import hsv_to_rgb
from contextvars import ContextVar
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, Self
from uuid import uuid4

import numpy as np
import param
from strenum import StrEnum

if TYPE_CHECKING:
    from collections.abc import Callable

    import xarray as xr

logger = logging.getLogger(__name__)


def hmap_canonical_input(dic: dict) -> tuple:
    """Return a hashable tuple of kwargs values that is the same for the same inputs.

    The values are ordered by key, e.g. {x=1,y=2} -> (1,2) and {y=2,x=1} -> (1,2).
    This is used so that keywords arguments can be hashed and converted to the tuple
    keys that are used for holomaps.

    Args:
        dic (dict): dictionary with keyword arguments and values in any order

    Returns:
        tuple: values of the dictionary always in the same order and hashable
    """
    return tuple(value for _, value in sorted(dic.items()))


def make_namedtuple(class_name: str, **fields: Any) -> tuple:
    """Make a named tuple instance from keyword arguments.

    Args:
        class_name (str): name of the named tuple
        **fields: field names and their values

    Returns:
        namedtuple: a named tuple with the fields as values
    """
    # The field names are only known at runtime, so typing.NamedTuple adds nothing.
    return namedtuple(class_name, fields)(*fields.values())  # noqa: PYI024 - field names are only known at runtime


def get_nearest_coords(dataset: xr.Dataset, collapse_list: bool = False, **kwargs: Any) -> dict:
    """Find the nearest coordinates in an xarray dataset based on provided coordinate values.

    Given an xarray dataset and kwargs of key-value pairs of coordinate values, return a dictionary
    of the nearest coordinate name-value pair that was found in the dataset.

    Args:
        dataset (xr.Dataset): The xarray dataset to search in
        collapse_list (bool, optional): If True, when a coordinate value is a list, only the first
                                       item is returned. Defaults to False.
        **kwargs: Key-value pairs where keys are coordinate names and values are points to find
                 the nearest match for

    Returns:
        dict: Dictionary of coordinate name-value pairs with the nearest values found in the dataset
    """
    selection = dataset.sel(method="nearest", **kwargs)
    cd = selection.coords.to_dataset().to_dict()["coords"]
    cd2 = {}
    for k, v in cd.items():
        cd2[k] = v["data"]
        if collapse_list and isinstance(cd2[k], list):
            cd2[k] = cd2[k][0]  # select the first item in the list
    return cd2


def get_nearest_coords1D(val: Any, coords: list[Any]) -> Any:  # noqa: N802 - public name, imported by callers
    """Find the closest coordinate to a given value in a list of coordinates.

    For numeric values, finds the value in coords that is closest to val.
    For non-numeric values, returns the exact match if found, otherwise returns val.

    Args:
        val (Any): The value to find the closest coordinate for
        coords (list[Any]): The list of coordinates to search in

    Returns:
        Any: The closest coordinate value from the list
    """
    if isinstance(val, (int, float)):
        return min(coords, key=lambda x_: abs(x_ - val))
    for i in coords:
        if val == i:
            return i
    return val


def hash_sha1(var: Any) -> str:
    """Hash a value without the PYTHONHASHSEED 'feature' that changes the hash per run.

    Converts input to a consistent SHA1 hash string. The text is encoded as UTF-8,
    which gives the same bytes as ASCII for ASCII text, so existing cache keys stay
    valid. Lone surrogates (from undecodable file names) pass through unchanged.

    Args:
        var (Any): The variable to hash

    Returns:
        str: A hexadecimal SHA1 hash of the string representation of the variable
    """
    if hasattr(var, "__bencher_hash__") and callable(var.__bencher_hash__):
        var = var.__bencher_hash__()
    return hashlib.sha1(
        str(var).encode("utf-8", "surrogatepass"), usedforsecurity=False
    ).hexdigest()


# numpy scalar kinds whose ``.item()`` is the same value as a Python scalar.
# datetime64 and timedelta64 are left out: their ``.item()`` can be an int of
# nanoseconds, which is not the same value.
_PLAIN_SCALAR_NUMPY_TYPES = (np.bool_, np.number, np.str_, np.bytes_)


def plain_scalar(value: Any) -> Any:
    """Return a numpy scalar as its Python twin; return any other value unchanged.

    ``np.float64(0.3)`` becomes ``0.3`` and ``np.int64(2)`` becomes ``2``, so they
    give the same text, and so the same hash, as the Python value.
    """
    # np.timedelta64 is an np.number subclass, so it must be left out by name.
    if isinstance(value, _PLAIN_SCALAR_NUMPY_TYPES) and not isinstance(value, np.timedelta64):
        return value.item()
    return value


def sample_cache_key(inputs: dict[str, Any], tag: str) -> str:
    """Return the per-sample cache key of a worker call.

    The key is the hash of the sorted inputs and the tag. A numpy scalar input is
    hashed as its Python twin, so a grid (which gives ``np.float64``) and a points
    sweep or an optimizer (which give ``float``) share entries for one value. A
    plain Python input keeps the key it had before numpy scalars were normalised.
    """
    return hash_sha1(([(k, plain_scalar(v)) for k, v in sorted(inputs.items())], tag))


def capitalise_words(message: str) -> str:
    """Given a string of lowercase words, capitalise them.

    Args:
        message (str): lower case string

    Returns:
        str: capitalised string where each word starts with an uppercase letter
    """
    return " ".join([word.capitalize() for word in message.split(" ")])


def un_camel(camel: str) -> str:
    """Given a snake_case string return a CamelCase string.

    Args:
        camel (str): camelcase string

    Returns:
        str: uncamelcased string
    """
    return capitalise_words(re.sub("([a-z])([A-Z])", r"\g<1> \g<2>", camel.replace("_", " ")))


def mult_tuple(inp: tuple[float, ...], val: float) -> tuple[float, ...]:
    """Multiply each element in a tuple by a scalar value.

    Args:
        inp (tuple[float, ...]): The input tuple of floats to multiply
        val (float): The scalar value to multiply each element by

    Returns:
        tuple[float, ...]: A new tuple with each element multiplied by val
    """
    return tuple(np.array(inp) * val)


def tabs_in_markdown(regular_str: str, spaces: int = 2) -> str:
    r"""Given a string with tabs in the form \t convert them to &nbsp; for markdown.

    Args:
        regular_str (str): A string with tabs in it
        spaces (int): the number of spaces per tab

    Returns:
        str: A string with sets of &nbsp; to represent the tabs in markdown
    """
    return regular_str.replace("\t", "".join(["&nbsp;"] * spaces))


def int_to_col(
    int_val: int, sat: float = 0.5, val: float = 0.95, alpha: float = -1
) -> tuple[float, float, float] | tuple[float, float, float, float]:
    """Use the golden angle to generate colors with minimum overlap between colors.

    See https://martin.ankerl.com/2009/12/09/how-to-create-random-colors-programmatically/

    Args:
        int_val (int): index of an object you want to color, this is mapped to hue in HSV
        sat (float, optional): saturation in HSV. Defaults to 0.5.
        val (float, optional): value in HSV. Defaults to 0.95.
        alpha (float, optional): transparency.  If -1 then only RGB is returned, if 0 or greater, RGBA is returned. Defaults to -1.

    Returns:
        tuple[float, float, float] | tuple[float, float, float, float]: either RGB or RGBA vector
    """
    golden_ratio_conjugate = (1 + math.sqrt(5)) / 2
    rgb = hsv_to_rgb(int_val * golden_ratio_conjugate, sat, val)
    if alpha >= 0:
        return (*rgb, alpha)
    return rgb


def lerp(
    value: float, input_low: float, input_high: float, output_low: float, output_high: float
) -> float:
    """Linear interpolation between two ranges.

    Maps a value from one range [input_low, input_high] to another range [output_low, output_high].

    Args:
        value (float): The input value to interpolate
        input_low (float): The lower bound of the input range
        input_high (float): The upper bound of the input range
        output_low (float): The lower bound of the output range
        output_high (float): The upper bound of the output range

    Returns:
        float: The interpolated value in the output range
    """
    input_low = float(input_low)
    return output_low + ((float(value) - input_low) / (float(input_high) - input_low)) * (
        float(output_high) - output_low
    )


def color_tuple_to_css(color: tuple[float, float, float]) -> str:
    """Convert a RGB color tuple to CSS rgb format string.

    Args:
        color (tuple[float, float, float]): RGB color tuple with values in range [0.0, 1.0]

    Returns:
        str: CSS color string in format 'rgb(r, g, b)' with values in range [0, 255]
    """
    return f"rgb{(color[0] * 255, color[1] * 255, color[2] * 255)}"


def color_tuple_to_255(color: tuple[float, float, float]) -> tuple[int, int, int]:
    """Convert a RGB color tuple with values in range [0.0, 1.0] to values in range [0, 255].

    Args:
        color (tuple[float, float, float]): RGB color tuple with values in range [0.0, 1.0]

    Returns:
        tuple[int, int, int]: RGB color tuple with values clamped to range [0, 255]
    """
    return (
        min(int(color[0] * 255), 255),
        min(int(color[1] * 255), 255),
        min(int(color[2] * 255), 255),
    )


# Context variable set by the job executor so that gen_path() can place
# media files into a per-job-key directory.  When set, media files are
# stored under ``cachedir/{folder}/{filename}/{job_key}/`` and cleanup
# is a simple ``rmtree`` of that directory.  When unset (standalone usage),
# falls back to UUID-based naming for backwards compatibility.
_current_job_key: ContextVar[str | None] = ContextVar("_current_job_key", default=None)

# Counter to disambiguate multiple gen_path() calls with the same arguments
# within a single job execution.
_gen_path_counter: ContextVar[dict | None] = ContextVar("_gen_path_counter", default=None)


def gen_path(filename: str, folder: str = "generic", suffix: str = ".dat") -> str:
    """Generate a path for a file in the cache directory.

    When called inside a benchmark sweep, files are placed in a per-job-key
    subdirectory so that cache overwrites can cleanly delete old media.
    Outside a sweep, falls back to UUID-based naming.

    Args:
        filename (str): Base name for the file
        folder (str, optional): Subfolder within cachedir. Defaults to "generic".
        suffix (str, optional): File extension. Defaults to ".dat".

    Returns:
        str: Absolute path to a file location
    """
    job_key = _current_job_key.get()
    if job_key is not None:
        path = Path(f"cachedir/{folder}/{filename}/{job_key}/")
        path.mkdir(parents=True, exist_ok=True)
        # Disambiguate multiple calls with the same arguments in one job.
        counters = _gen_path_counter.get()
        if counters is None:
            counters = {}
            _gen_path_counter.set(counters)
        base = f"{folder}/{filename}"
        n = counters.get(base, 0)
        counters[base] = n + 1
        stem = filename if n == 0 else f"{filename}_{n}"
        return f"{path.absolute().as_posix()}/{stem}{suffix}"
    # Standalone / legacy fallback: UUID-based
    path = Path(f"cachedir/{folder}/{filename}/")
    path.mkdir(parents=True, exist_ok=True)
    return f"{path.absolute().as_posix()}/{filename}_{uuid4()}{suffix}"


def gen_video_path(video_name: str = "vid", extension: str = ".mp4") -> str:
    """Generate a unique path for a video file in the cache directory.

    Args:
        video_name (str, optional): Base name for the video file. Defaults to "vid".
        extension (str, optional): Video file extension. Defaults to ".mp4".

    Returns:
        str: Absolute path to a unique video file location
    """
    return gen_path(video_name, "vid", extension)


def gen_image_path(image_name: str = "img", filetype: str = ".png") -> str:
    """Generate a unique path for an image file in the cache directory.

    Args:
        image_name (str, optional): Base name for the image file. Defaults to "img".
        filetype (str, optional): Image file extension. Defaults to ".png".

    Returns:
        str: Absolute path to a unique image file location
    """
    return gen_path(image_name, "img", filetype)


# Measured against rerun-sdk 0.40, 0.41 and 0.42: an application ID made of these
# characters, at most this long, reaches the recording unchanged.
RERUN_APPLICATION_ID_MAX_LEN = 180
_RERUN_APPLICATION_ID_DISALLOWED = re.compile(r"[^A-Za-z0-9_\-:\[\] ]")
_RERUN_APPLICATION_ID_DIGEST_LEN = 8


def rerun_application_id(name: str) -> str:
    """Return *name* as an application ID that rerun keeps as it is.

    rerun (0.37 and later) treats an application ID as an entry name. When an ID has
    any other character, rerun renames it with a hash suffix and logs a migration
    warning: ``"bencher/MyBench" -> "bencher-MyBench17b8"``. A test that ran every
    printable ASCII character against rerun-sdk 0.40, 0.41 and 0.42 found that rerun
    keeps these characters: ASCII letters, digits, ``_``, ``-``, ``:``, ``[``, ``]`` and
    space. It also keeps an ID of up to 180 characters.

    A name that is already such an ID comes back unchanged. Any other name has each
    other character changed to ``-``, is cut short, and gets ``-`` and the first 8 hex
    characters of the SHA-1 of the original name at the end, at most 180 characters in
    all. The suffix keeps two names apart that change to the same text, such as
    ``"a/b"`` and ``"a.b"``, and it is the same on every run. An empty name gives
    ``"bencher"``, because rerun does not accept an empty ID.
    """
    if not name:
        return "bencher"
    if len(name) <= RERUN_APPLICATION_ID_MAX_LEN and not _RERUN_APPLICATION_ID_DISALLOWED.search(
        name
    ):
        return name
    # "surrogatepass": a str may hold an unpaired surrogate, which plain utf-8 rejects.
    data = name.encode("utf-8", "surrogatepass")
    digest = hashlib.sha1(data, usedforsecurity=False).hexdigest()
    digest = digest[:_RERUN_APPLICATION_ID_DIGEST_LEN]
    keep = RERUN_APPLICATION_ID_MAX_LEN - _RERUN_APPLICATION_ID_DIGEST_LEN - 1
    return f"{_RERUN_APPLICATION_ID_DISALLOWED.sub('-', name)[:keep]}-{digest}"


def gen_rerun_data_path(rrd_name: str = "rrd", filetype: str = ".rrd") -> str:
    """Generate a unique path for a rerun data file in the cache directory.

    Args:
        rrd_name (str, optional): Base name for the rerun data file. Defaults to "rrd".
        filetype (str, optional): File extension. Defaults to ".rrd".

    Returns:
        str: Absolute path to a unique rerun data file location
    """
    return gen_path(rrd_name, "rrd", filetype)


def resolve_aggregate(
    aggregate: bool | int | list[str] | None,
    input_var_names: list[str] | None = None,
) -> list[str] | None:
    """Resolve the ``aggregate`` convenience parameter into a list of dimension names.

    Args:
        aggregate: Aggregation specification.

            - None / False: no aggregation
            - True: aggregate all but the first input dim, collapsing data
              to 1-D (the minimum for meaningful plots). With 0 or 1 input
              vars there is nothing to aggregate and None is returned.
            - int N: aggregate last N input dims (requires input_var_names)
            - list[str]: aggregate exactly these dims (validated only when
              input_var_names is provided)
        input_var_names: Names of input variables (in order).  When None,
            list[str] values pass through without validation and True/int
            raise ValueError (no context to resolve against).

    Returns:
        List of dimension names to aggregate over, or None.

    Raises:
        ValueError: If int is out of range, list contains unknown names, or
            True/int used without input_var_names.
        TypeError: If aggregate is an unsupported type.
    """
    if aggregate is None or aggregate is False:
        return None
    if aggregate is True:
        if input_var_names is None:
            raise ValueError("aggregate=True requires input_var_names")
        if len(input_var_names) <= 1:
            return None
        # Keep the first input dim (x-axis) and aggregate the rest
        return list(input_var_names[1:])
    if isinstance(aggregate, int):
        if input_var_names is None:
            raise ValueError("aggregate=<int> requires input_var_names")
        if aggregate < 1:
            raise ValueError(f"aggregate must be >= 1, got {aggregate}")
        if aggregate > len(input_var_names):
            raise ValueError(
                f"aggregate={aggregate} exceeds number of input vars ({len(input_var_names)})"
            )
        return list(input_var_names[-aggregate:])
    if isinstance(aggregate, list):
        non_str = [v for v in aggregate if not isinstance(v, str)]
        if non_str:
            bad_types = sorted({type(v).__name__ for v in non_str})
            raise TypeError(f"aggregate list elements must be str, got element types {bad_types}")
        if input_var_names is not None:
            unknown = set(aggregate) - set(input_var_names)
            if unknown:
                raise ValueError(f"aggregate contains unknown input var names: {sorted(unknown)}")
        return list(aggregate)
    raise TypeError(
        f"aggregate must be bool, int, list[str], or None, got {type(aggregate).__name__}"
    )


class AggFn(StrEnum):
    """The aggregation-function vocabulary — the single source of truth (plan 23 C11).

    Every other spelling derives from this enum: ``AGG_FN_MAP``'s keys, the
    ``BenchCfg.agg_fn`` ``param.ObjectSelector``'s objects, and the ``agg_fn``
    signature annotations on the result classes.

    Explicit lowercase values rather than ``auto()``: ``strenum``'s ``auto()``
    yields the member *name* verbatim (``'MEAN'``), and these strings are the
    exact values ``BenchCfg.agg_fn`` accepts, so they are pinned here
    (plan 23 D4).

    Note for callers that *forward a default into* ``BenchCfg``: pass
    ``AggFn.MEAN.value``, not ``AggFn.MEAN``. ``param`` stores whatever it is
    handed, so the member would make ``type(bench_cfg.agg_fn)`` an ``AggFn``
    where every other path leaves it a plain ``str``. Consumers normalize
    anyway, but keeping the stored type uniform is what makes the descriptor's
    contract (plain strings) true. Reading code should call
    :func:`normalize_agg_fn` and not care which it got.
    """

    MEAN = "mean"
    SUM = "sum"
    MAX = "max"
    MIN = "min"
    MEDIAN = "median"


def normalize_agg_fn(agg_fn: AggFn | str | None) -> AggFn:
    """Coerce ``agg_fn`` to an ``AggFn`` member at the boundary.

    ``None`` means the default (``AggFn.MEAN``) — public signatures declare
    ``agg_fn: AggFn | str | None`` and forward it unchanged. A raw string read
    from ``BenchCfg.agg_fn`` (a ``param.ObjectSelector`` holding plain strings)
    is not a type a checker can establish, so constructing the enum here is
    what licenses the exhaustive ``match`` downstream (plan 24 A2/A3).

    Args:
        agg_fn: An ``AggFn`` member, one of its string values, or ``None``.

    Returns:
        AggFn: The corresponding member.

    Raises:
        ValueError: If ``agg_fn`` is not an ``AggFn`` member or one of its
            values. Raised at plot/aggregation call time, never mid-sweep.
    """
    if agg_fn is None:
        return AggFn.MEAN
    try:
        return AggFn(agg_fn)
    except ValueError:
        msg = f"Unknown agg_fn={agg_fn!r}, must be one of {sorted(m.value for m in AggFn)}"
        # Case-folding hint: the plotting path used to lowercase agg_fn before
        # dispatch, so `agg_fn="MEAN"` worked there (and only there — plot_sweep
        # and optimize always rejected it). That leniency is gone; name the fix
        # rather than leaving the caller to diff the two spellings.
        if isinstance(agg_fn, str):
            folded = agg_fn.lower()
            if folded in {m.value for m in AggFn}:
                msg += f" (the vocabulary is lowercase; did you mean {folded!r}?)"
        raise ValueError(msg) from None


AGG_FN_MAP: dict[AggFn, Callable] = {
    AggFn.MEAN: lambda vals: float(np.nanmean(vals)),
    AggFn.SUM: lambda vals: float(np.nansum(vals)),
    AggFn.MAX: lambda vals: float(np.nanmax(vals)),
    AggFn.MIN: lambda vals: float(np.nanmin(vals)),
    AggFn.MEDIAN: lambda vals: float(np.nanmedian(vals)),
}


def callable_name(any_callable: Callable[..., Any]) -> str:
    """Extract the name of a callable object, handling various callable types.

    This function attempts to extract the name of a callable object, including
    regular functions, partial functions, and other callables.

    Args:
        any_callable (Callable[..., Any]): The callable object to get the name from

    Returns:
        str: The name of the callable
    """
    if isinstance(any_callable, partial):
        return any_callable.func.__name__
    try:
        return any_callable.__name__
    except AttributeError:
        return str(any_callable)


def listify(obj: Any) -> list[Any] | None:
    """Convert an object to a list if it's not already a list.

    This function handles conversion of various object types to lists, with special
    handling for None values and existing list/tuple types.

    Args:
        obj (Any): The object to convert to a list

    Returns:
        list[Any] | None: A list containing the object, the object itself if it was
            already a list, a list from the tuple if it was a tuple, or None if the
            input was None
    """
    if obj is None:
        return None
    if isinstance(obj, list):
        return obj
    if isinstance(obj, tuple):
        return list(obj)
    return [obj]


def get_name(var: Any) -> str:
    """Extract the name from a variable, handling param.Parameter objects.

    Args:
        var (Any): The variable to extract the name from

    Returns:
        str: The name of the variable

    Raises:
        ValueError: If *var* is a Parameter that was never named.
    """
    if isinstance(var, param.Parameter):
        if var.name is None:
            # `param.Parameter.name` is None until the descriptor is bound to a class
            # attribute (or named by a builder like bn.sweep()/bn.box()). Plan 19's
            # declaration check rejects unnamed variables before a sweep runs, so this
            # is a statement of that contract, not a reachable path through plot_sweep.
            # Without it this function's `-> str` was simply untrue and every caller
            # inherited a None it had no way to see.
            raise ValueError(
                f"{type(var).__name__} instance has no name. A param.Parameter is only "
                "named once it is bound to a class attribute, or by a builder such as "
                "bn.sweep() / bn.box(); declare it on your ParametrizedSweep subclass."
            )
        return var.name
    return var


def params_to_str(param_list: list[param.Parameter]) -> list[str]:
    """Convert a list of param.Parameter objects to a list of their names.

    Args:
        param_list (list[param.Parameter]): List of parameter objects

    Returns:
        list[str]: List of parameter names
    """
    return [get_name(i) for i in param_list]


def label_with_units(var: Any) -> str:
    """Axis label for a variable: ``name [units]``, or just ``name`` if it has no units.

    Args:
        var (Any): A parameter-like object with a ``name`` and optional ``units`` attribute

    Returns:
        str: The axis label, e.g. ``"throughput [ops/s]"`` or ``"throughput"``
    """
    units = getattr(var, "units", "") or ""
    # "ul" is the sweep-variable convention for unitless (see sweep_base.describe_variable)
    return f"{var.name} [{units}]" if units and units != "ul" else var.name


def publish_file(filepath: str, remote: str, branch_name: str) -> None:  # pragma: no cover
    """Publish a file by force-pushing it to a branch of a git remote.

    Creates a fresh single-commit repository in a temporary directory containing
    only *filepath* and force-pushes it to *branch_name* on *remote*, so no
    existing repository data needs to be downloaded.

    This function does not return a URL: the address at which the pushed file is
    viewable depends on the git provider, so callers construct it themselves from
    *remote* and *branch_name* (see ``publish_and_view_rrd`` in
    ``bencher/utils_rrd.py``, whose ``content_callback`` does exactly that).

    Args:
        filepath (str): Path of the local file to publish.
        remote (str): URL of the git remote to push to, e.g.
            ``"https://github.com/user/repo.git"``.
        branch_name (str): Branch to force-push the file to.
    """
    with tempfile.TemporaryDirectory() as temp_dir:
        shutil.copy(filepath, temp_dir)
        filename = Path(filepath).name
        filepath_tmp = Path(temp_dir) / filename

        logger.info(f"created report at: {filepath_tmp.absolute()}")

        # create a new git repo and add files to that.  Push the file to another arbitrary repo.  The aim of doing it this way is that no data needs to be downloaded.

        def git(*args: str) -> None:
            # git is resolved from PATH like any other developer tool.
            subprocess.run(["git", *args], cwd=temp_dir, check=True)  # noqa: S607 - git from PATH

        git("init")
        git("branch", "-m", branch_name)
        git("add", filename)
        git("commit", "-m", f"publish {branch_name}")
        git("remote", "add", "origin", remote)
        git("push", "--set-upstream", "origin", branch_name, "-f")


class _Unset:
    """Sentinel for distinguishing 'not provided' from 'explicitly passed the default'."""

    _instance = None

    def __new__(cls) -> Self:
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self) -> str:
        return "<UNSET>"

    def __bool__(self) -> bool:
        return False


UNSET = _Unset()


def normalize_subsampling_divisions_kwargs(
    *,
    subsampling_divisions: int | _Unset,
    max_subsampling_divisions: int | None,
    kwargs: dict[str, Any],
    default_subsampling_divisions: int = 2,
    stacklevel: int = 2,
) -> tuple[int, int | None, bool]:
    """Translate deprecated ``level``/``max_level`` kwargs to ``subsampling_divisions``/``max_subsampling_divisions``.

    *subsampling_divisions* should be passed as ``UNSET`` when the caller did not provide it,
    so that ``run(subsampling_divisions=2, level=3)`` correctly raises ``TypeError`` instead of
    silently preferring ``level``.

    Returns ``(subsampling_divisions, max_subsampling_divisions, subsampling_divisions_was_set)`` where *subsampling_divisions_was_set*
    is ``True`` when the caller explicitly provided *subsampling_divisions* or *level*.

    Raises ``TypeError`` when old and new names are both provided.
    """
    import warnings

    subsampling_divisions_was_set = subsampling_divisions is not UNSET
    # `isinstance` rather than `is UNSET`: both express the same runtime test, but only
    # the former discharges `_Unset` from the declared `int | _Unset`, which is what
    # establishes the `int` in the return type. Coercing with `int()` at the return would
    # also have satisfied the checker, but it would silently truncate a float handed in
    # through the untyped `level` kwarg.
    resolved: int = (
        default_subsampling_divisions
        if isinstance(subsampling_divisions, _Unset)
        else subsampling_divisions
    )

    if "level" in kwargs:
        if subsampling_divisions_was_set:
            raise TypeError(
                "Cannot pass both 'level' and 'subsampling_divisions'; use 'subsampling_divisions' only."
            )
        warnings.warn(
            "The 'level' parameter is deprecated; use 'subsampling_divisions' instead.",
            DeprecationWarning,
            stacklevel=stacklevel,
        )
        resolved = kwargs.pop("level")
        subsampling_divisions_was_set = True
    if "max_level" in kwargs:
        if max_subsampling_divisions is not None:
            raise TypeError(
                "Cannot pass both 'max_level' and 'max_subsampling_divisions'; use 'max_subsampling_divisions' only."
            )
        warnings.warn(
            "The 'max_level' parameter is deprecated; use 'max_subsampling_divisions' instead.",
            DeprecationWarning,
            stacklevel=stacklevel,
        )
        max_subsampling_divisions = kwargs.pop("max_level")
    return resolved, max_subsampling_divisions, subsampling_divisions_was_set


def github_content(remote: str, branch_name: str, filename: str) -> str:  # pragma: no cover
    raw = remote.replace(".git", "").replace(
        "https://github.com/", "https://raw.githubusercontent.com/"
    )
    return f"{raw}/{branch_name}/{filename}?token=$(date +%s)"
