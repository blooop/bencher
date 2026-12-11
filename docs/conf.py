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

# autoapi documents most class attributes itself. Render a docstring's
# "Attributes:" section as :ivar: fields on the class, not as a second ".. attribute::"
# entry, so the same attribute is not described twice on one page. setup() below gives an
# anchor to an :ivar: that autoapi does not document.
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


def _anchor_ivar_fields(app, domain, objtype, contentnode):
    """Give each ``:ivar:`` of a class an attribute anchor and an index entry.

    With ``napoleon_use_ivar`` a docstring "Attributes:" entry is a field, not an object,
    so an attribute that only the docstring names has no ``id`` and no general-index
    entry. This adds both, and registers the name with the Python domain so ``:py:attr:``
    resolves. A name that autoapi already documents as a real attribute is skipped, so
    no duplicate object description comes back.
    """
    if domain != "py" or objtype not in ("class", "exception"):
        return
    from docutils import nodes
    from sphinx import addnodes

    signature = contentnode.parent[0]
    class_name = signature.get("fullname")
    module = signature.get("module")
    if not class_name:
        return
    class_path = f"{module}.{class_name}" if module else class_name
    py = app.env.get_domain("py")
    for field in contentnode.findall(nodes.field):
        words = field[0].astext().split()
        if words[:1] not in (["ivar"], ["var"], ["cvar"]) or len(words) == 1:
            continue
        full_name = f"{class_path}.{words[-1]}"
        if full_name in py.objects:
            continue
        py.note_object(full_name, "attribute", full_name, location=field)
        index = addnodes.index(
            entries=[("single", f"{words[-1]} ({class_path} attribute)", full_name, "", None)]
        )
        target = nodes.inline("", "", ids=[full_name])
        body = field[1]
        first = body[0] if len(body) and isinstance(body[0], nodes.paragraph) else body
        first.insert(0, target)
        first.insert(0, index)


def setup(app):
    app.connect("object-description-transform", _anchor_ivar_fields)
    app.connect("build-finished", _write_llms_txt)
