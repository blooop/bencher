"""Surfacing for render failures that must not silently shrink a report.

A plot that raises used to be recorded with ``logger.exception`` and nothing
else.  Loggers are off by default in library use, so the report was written
*missing whole plots* while every caller-visible signal still said success: no
warning, a zero exit code, and an HTML file that looks complete unless you
already know which plot should have been there.

Every failure now leaves two marks instead of one:

* a :mod:`warnings` warning, so an embedding test runner (pytest's warnings
  summary, ``-W error``) sees it without configuring logging;
* a visible pane in the report itself, so the gap is legible to whoever opens
  the HTML rather than only to whoever re-runs it.

The logger call is kept for callers that already capture it.
"""

from __future__ import annotations

import contextlib
import logging
import traceback
import warnings
from contextvars import ContextVar
from typing import TYPE_CHECKING

from bencher.optional_deps import pn

if TYPE_CHECKING:
    from collections.abc import Generator

logger = logging.getLogger(__name__)


class RenderFailedWarning(UserWarning):
    """A plot could not be rendered; the report is missing it."""


def report_render_failure(what: str, exc: BaseException) -> pn.pane.Markdown:
    """Log, warn about, and build a visible pane for a failed render of *what*.

    Returns the pane to append in place of the plot that failed, so a caller can
    keep rendering the rest of the report.

    The traceback comes from *exc* rather than from the ambient
    ``sys.exc_info()``, so a caller that has already left its ``except`` block
    (or never had one) still gets the real traceback in the log instead of
    ``NoneType: None``.
    """
    logger.error("%s failed", what, exc_info=exc)
    warnings.warn(
        f"{what} failed to render ({type(exc).__name__}: {exc}); the report is missing this plot",
        RenderFailedWarning,
        stacklevel=3,
    )
    detail = "".join(traceback.format_exception_only(type(exc), exc)).strip()
    return pn.pane.Markdown(
        f"### ⚠️ {what} failed to render\n\n"
        f"```\n{detail}\n```\n\n"
        "The rest of this report rendered normally. This pane marks a plot that "
        "is missing, so an incomplete report cannot be mistaken for a complete one.",
        name=f"{what} (failed)",
    )


class HeldRenderFailures:
    """Report render failures, but hold their warnings until every plot has run.

    A filter that turns the warning into an error (``-W error``) would otherwise
    raise inside report_render_failure, before it builds the failure pane, and stop
    the plots after the failed one. Get a holder from :func:`held_render_failures`,
    which emits the held warnings once the outermost rendering loop has finished, so
    such a filter still raises, once every plot has had its turn.
    """

    def __init__(self) -> None:
        self._held: list[warnings.WarningMessage] = []

    def report(self, what: str, exc: BaseException) -> pn.pane.Markdown:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            pane = report_render_failure(what, exc)
        self._held.extend(caught)
        return pane

    def _release(self) -> None:
        """Emit the held warnings, attributed to the caller of the rendering method.

        Every held warning is emitted, also when a filter turns one into an error.
        The first such error is then raised, and each later one is attached to it
        as a note, so no failure is lost.
        """
        held, self._held = self._held, []
        first: Warning | None = None
        for w in held:
            try:
                warnings.warn(w.message, stacklevel=_CALLER_OF_RENDERING_METHOD)
            except Warning as err:
                if first is None:
                    first = err
                else:
                    first.add_note(str(err))
        if first is not None:
            raise first

    def _release_on_error(self) -> None:
        """Emit the held warnings while an exception propagates.

        A filter that turns a warning into an error must not replace that exception,
        so such an error is suppressed and the original propagates.
        """
        held, self._held = self._held, []
        for w in held:
            with contextlib.suppress(Warning):
                warnings.warn(w.message, stacklevel=_CALLER_OF_RENDERING_METHOD)


# The frames from warnings.warn: the release method, the held_render_failures
# generator, the contextmanager's __exit__, the rendering method, and its caller.
_CALLER_OF_RENDERING_METHOD = 5

_ENCLOSING: ContextVar[HeldRenderFailures | None] = ContextVar("_ENCLOSING", default=None)


@contextlib.contextmanager
def held_render_failures() -> Generator[HeldRenderFailures]:
    """The holder that a rendering loop reports its failures to.

    Inside an enclosing rendering loop this is that loop's holder, and the
    enclosing loop emits the warnings: a release here would raise under
    ``-W error`` in the middle of the outer loop, which would catch that error as a
    failed plot. Otherwise a new holder encloses the block and emits its warnings
    on exit; if an exception propagates, it emits them without replacing it.
    """
    enclosing = _ENCLOSING.get()
    if enclosing is not None:
        yield enclosing
        return
    holder = HeldRenderFailures()
    token = _ENCLOSING.set(holder)
    try:
        yield holder
    except BaseException:
        _ENCLOSING.reset(token)
        holder._release_on_error()  # noqa: SLF001 - this module owns the holder's release
        raise
    _ENCLOSING.reset(token)
    holder._release()  # noqa: SLF001 - this module owns the holder's release
