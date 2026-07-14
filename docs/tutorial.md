# Tutorial Package

The package under `examples/tutorial/acme_widgets` is intentionally small, but
it exercises the important 0.1 analysis paths.

## Build it

```console
pyinc-docs build examples/tutorial/acme_widgets \
  --title "Acme Widgets API" \
  --stats
```

The pages and ordinary navigation work when `site/index.html` is opened
directly. Interactive search loads `symbols.json` with `fetch`, which many
browsers block for `file://` pages. Serve the directory with any static server
when you want to use search; for example:

```console
python -m http.server --directory site 8000
```

Then visit `http://localhost:8000/`. HTTP serving is deliberately outside the
`pyinc-docs` command itself.

## Follow the symbols

`models.py` defines `Widget`, its constructor, a property, and a public method.
`formatting.py` imports `Widget` explicitly, so its parameter and return
annotations link to `acme_widgets.models.Widget`.

`catalog.py` imports `Widget` only while type checking and uses quoted
annotations at runtime. The compiler still treats the import as a one-hop local
link. It does not import or execute the tutorial package.

The root `__init__.py` names explicit local imports in a static `__all__`. Those
names appear as the package's re-exported public surface. The nested
`renderers` directory has its own `__init__.py`, demonstrating recursive regular
subpackage discovery.

## Try edits

Run one build, make one change, and build again with `--stats`.

1. Change spacing or a private implementation body in `models.py`. Source
   decoding and parsing execute, but the extracted API should backdate and
   rendering should be reused.
2. Change the `Widget.label` docstring. The module API changes and the affected
   module page and search record update.
3. Rename `Widget` and update its explicit imports. The workspace index and
   one-hop annotation links change.
4. Add a module. Discovery changes, a new module page is created, and index and
   search outputs update.
5. Edit a generated HTML file without changing source. The next build reports a
   repair and restores the exact desired bytes.
6. Introduce a syntax error. The command fails while the prior valid output tree
   and checkpoint remain byte-for-byte unchanged.

For each scenario, copy the package to a new directory, build it with an empty
state and output root, and compare the result to the warm build. The trees must
match byte-for-byte. This fresh-build comparison is the central correctness
test for the project.

## Build pyinc-docs with itself

After installing the checkout, generate the project's own API reference:

```console
pyinc-docs build src/pyinc_docs \
  -o site \
  --state-dir .pyinc-docs \
  --title "pyinc-docs API" \
  --stats
```

The release workflow repeats this operation with the installed wheel from a
clean environment and deploys that exact generated site to GitHub Pages only
after artifact validation succeeds.
