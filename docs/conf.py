# Configuration file for the Sphinx documentation builder.
#
# For the full list of built-in configuration values, see the documentation:
# https://www.sphinx-doc.org/en/master/usage/configuration.html

# -- Project information -----------------------------------------------------
# https://www.sphinx-doc.org/en/master/usage/configuration.html#project-information

from importlib import metadata
from pathlib import Path

copyright = "2025, Austin Gregg-Smith"  # noqa: A001 - Sphinx reads this config name
author = "Austin Gregg-Smith"
release = metadata.version("holobench")
project = f"bencher {release}"


# -- General configuration ---------------------------------------------------
# https://www.sphinx-doc.org/en/master/usage/configuration.html#general-configuration

extensions = [
    "myst_parser",
    "sphinx.ext.napoleon",
    "autoapi.extension",
    "sphinx_copybutton",
    "sphinxcontrib.mermaid",
]

templates_path = ["_templates"]
exclude_patterns = ["_build", "Thumbs.db", ".DS_Store"]

# Generate anchors for headings h1-h4 in markdown pages so that intra- and
# cross-page links of the form `[text](page.md#some-heading)` resolve. Without
# this myst emits no heading ids at all and every such link is a broken
# reference.
myst_heading_anchors = 4

# `plot_plugin_design.md` is a design document kept in-tree but deliberately not
# linked from the toctree, so sphinx reports it as "not included in any toctree".
# That warning is expected.


# -- Options for HTML output -------------------------------------------------
# https://www.sphinx-doc.org/en/master/usage/configuration.html#options-for-html-output

html_theme = "sphinx_rtd_theme"
html_static_path = ["_static"]
html_css_files = ["custom.css"]
html_js_files = ["bencher-embed.js"]

# Copy HTML reports and thumbnails into the build (only if generated)
# Reports live in docs/_extra/reference/meta/ to mirror the built output structure
_extra_dir = Path(__file__).parent / "_extra"
html_extra_path = ["_extra"] if _extra_dir.is_dir() else []

autoapi_dirs = ["../bencher"]
autoapi_ignore = ["*example_*", "*example*", "*experimental*"]
# The autoapi defaults without "private-members": a name that starts with "_" is not
# public API, so the docs do not publish it.
autoapi_options = [
    "members",
    "undoc-members",
    "show-inheritance",
    "show-module-summary",
    "special-members",
    "imported-members",
]

# autoapi already documents every class attribute. Render a docstring's "Attributes:"
# section as :ivar: fields on the class, not as a second ".. attribute::" entry, so the
# same attribute is not described twice on one page.
napoleon_use_ivar = True

# -- llms.txt ------------------------------------------------------------------
# Serve the agent guide as llms.txt at the root of the built site. It is copied at
# build time from the one source, bencher/AGENT_GUIDE.md, which also ships in the
# wheel and prints with `bencher guide`.
_AGENT_GUIDE = Path(__file__).parent.parent / "bencher" / "AGENT_GUIDE.md"


def _write_llms_txt(app, exception):
    if exception is None and app.builder.format == "html":
        (Path(app.outdir) / "llms.txt").write_text(
            _AGENT_GUIDE.read_text(encoding="utf-8"), encoding="utf-8"
        )


def setup(app):
    app.connect("build-finished", _write_llms_txt)
