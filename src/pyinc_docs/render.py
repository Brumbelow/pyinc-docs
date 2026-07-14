"""Deterministic HTML, JSON, CSS, and search rendering queries."""

from __future__ import annotations

import html
import json

from pyinc import Database, query

from .analysis import PROJECT_CONFIG, linked_module_model, workspace_index, workspace_layout
from .models import LinkedSymbolPayload


def _escape(value: str) -> str:
    return html.escape(value, quote=True)


def _doc_html(docstring: str) -> str:
    paragraphs: list[str] = []
    current: list[str] = []
    for line in docstring.strip().split("\n"):
        if line.strip():
            current.append(line)
        elif current:
            lines = "<br>\n".join(_escape(item) for item in current)
            paragraphs.append(f'<p class="doc">{lines}</p>')
            current = []
    if current:
        lines = "<br>\n".join(_escape(item) for item in current)
        paragraphs.append(f'<p class="doc">{lines}</p>')
    return "\n".join(paragraphs)


def _signature_html(signature: str, links: tuple[tuple[int, int, str], ...]) -> str:
    result: list[str] = []
    cursor = 0
    for start, end, url in sorted(links):
        if start < cursor or end <= start or end > len(signature):
            continue
        result.append(_escape(signature[cursor:start]))
        result.append(f'<a href="{_escape(url)}">{_escape(signature[start:end])}</a>')
        cursor = end
    result.append(_escape(signature[cursor:]))
    return "".join(result)


@query(key="pyinc-docs:configured-title-v1")
def configured_title(db: Database, source: str) -> str:
    configured_source, title = PROJECT_CONFIG.read(db)
    if configured_source != source:
        raise ValueError("project configuration does not match the requested source root")
    return title


def _page(title: str, body: str, *, asset_prefix: str) -> str:
    return (
        "<!doctype html>\n"
        '<html lang="en">\n'
        "<head>\n"
        '  <meta charset="utf-8">\n'
        '  <meta name="viewport" content="width=device-width, initial-scale=1">\n'
        '  <meta name="generator" content="pyinc-docs 0.1">\n'
        f"  <title>{_escape(title)}</title>\n"
        f'  <link rel="stylesheet" href="{asset_prefix}assets/style.css">\n'
        "</head>\n"
        "<body>\n"
        f"{body}\n"
        "</body>\n"
        "</html>\n"
    )


def _symbol_html(symbol: LinkedSymbolPayload) -> str:
    _name, qualified, kind, signature, docstring, _summary, links = symbol
    doc = _doc_html(docstring)
    if doc:
        doc = f"\n{doc}"
    return (
        f'<section class="symbol {kind}" id="{_escape(qualified)}">\n'
        f'  <div class="kind">{_escape(kind)}</div>\n'
        f"  <h2>{_escape(qualified.rsplit('.', 1)[-1])}</h2>\n"
        f"  <pre><code>{_signature_html(signature, links)}</code></pre>{doc}\n"
        "</section>"
    )


@query(key="pyinc-docs:render-module-v1")
def render_module(db: Database, source: str, module: str) -> bytes:
    title = configured_title(db, source)
    _module, docstring, _summary, symbols, _warnings = linked_module_model(db, source, module)
    module_doc = _doc_html(docstring)
    if not module_doc:
        module_doc = '<p class="empty">No module documentation.</p>'
    symbol_html = "\n".join(_symbol_html(symbol) for symbol in symbols)
    if not symbol_html:
        symbol_html = '<p class="empty">No public symbols.</p>'
    body = (
        '<header class="site-header">\n'
        f'  <a href="../index.html">{_escape(title)}</a>\n'
        "</header>\n"
        f'<main id="{_escape(module)}">\n'
        f'  <p class="eyebrow">Module</p>\n'
        f"  <h1>{_escape(module)}</h1>\n"
        f"  {module_doc}\n"
        f'  <div class="symbols">\n{symbol_html}\n  </div>\n'
        "</main>"
    )
    return _page(f"{module} — {title}", body, asset_prefix="../").encode("utf-8")


@query(key="pyinc-docs:module-index-record-v1")
def module_index_record(db: Database, source: str, module: str) -> tuple[str, str, int]:
    linked = linked_module_model(db, source, module)
    return module, linked[2], len(linked[3])


@query(key="pyinc-docs:render-index-v1")
def render_index(db: Database, source: str) -> bytes:
    title = configured_title(db, source)
    modules, _warnings = workspace_layout(db, source)
    rows: list[str] = []
    for module, _path, _is_package in modules:
        _name, summary, count = module_index_record(db, source, module)
        description = _escape(summary) if summary else "No module summary."
        rows.append(
            '<li class="module-card">'
            f'<a href="modules/{_escape(module)}.html">{_escape(module)}</a>'
            f'<span class="symbol-count">{count} symbols</span>'
            f"<p>{description}</p>"
            "</li>"
        )
    body = (
        '<header class="site-header">\n'
        f"  <strong>{_escape(title)}</strong>\n"
        "</header>\n"
        "<main>\n"
        f'  <p class="eyebrow">Python API reference</p>\n'
        f"  <h1>{_escape(title)}</h1>\n"
        '  <label class="search-label" for="symbol-search">Search symbols</label>\n'
        '  <input id="symbol-search" type="search" autocomplete="off" '
        'placeholder="Module, symbol, or summary">\n'
        '  <ul id="search-results" class="search-results" hidden></ul>\n'
        '  <h2 class="modules-heading">Modules</h2>\n'
        f'  <ul class="module-grid">{"".join(rows)}</ul>\n'
        "</main>\n"
        '<script src="assets/search.js"></script>'
    )
    return _page(title, body, asset_prefix="").encode("utf-8")


def _symbol_record(module: str, symbol: LinkedSymbolPayload) -> dict[str, str]:
    _name, qualified, kind, signature, _docstring, summary, _links = symbol
    return {
        "kind": kind,
        "module": module,
        "qualified_name": qualified,
        "signature": signature,
        "summary": summary,
        "url": f"modules/{module}.html#{qualified}",
    }


@query(key="pyinc-docs:symbol-records-v1")
def symbol_records(
    db: Database, source: str, module: str
) -> tuple[tuple[str, str, str, str, str, str], ...]:
    linked = linked_module_model(db, source, module)
    records: list[tuple[str, str, str, str, str, str]] = [
        (
            module,
            module,
            "module",
            f"module {module}",
            linked[2],
            f"modules/{module}.html#{module}",
        )
    ]
    for symbol in linked[3]:
        record = _symbol_record(module, symbol)
        records.append(
            (
                record["module"],
                record["qualified_name"],
                record["kind"],
                record["signature"],
                record["summary"],
                record["url"],
            )
        )
    return tuple(sorted(records))


@query(key="pyinc-docs:render-symbols-json-v1")
def render_symbols_json(db: Database, source: str) -> bytes:
    modules = workspace_index(db, source)
    records: list[dict[str, str]] = []
    for module, _exports in modules:
        for record in symbol_records(db, source, module):
            record_module, qualified, kind, signature, summary, url = record
            records.append(
                {
                    "kind": kind,
                    "module": record_module,
                    "qualified_name": qualified,
                    "signature": signature,
                    "summary": summary,
                    "url": url,
                }
            )
    payload = {
        "generator": "pyinc-docs",
        "schema_version": 1,
        "symbols": sorted(
            records,
            key=lambda item: (
                item["module"],
                item["qualified_name"],
                item["kind"],
                item["signature"],
                item["url"],
            ),
        ),
    }
    return (
        json.dumps(payload, ensure_ascii=True, sort_keys=True, separators=(",", ":")) + "\n"
    ).encode("utf-8")


@query(key="pyinc-docs:render-style-v1")
def render_style(db: Database) -> bytes:
    del db
    return b""":root {
  color-scheme: light dark;
  --bg: #f7f4ed;
  --panel: #fffdf7;
  --text: #22211f;
  --muted: #6d685f;
  --line: #d8d1c4;
  --accent: #075e54;
  --code: #eee9df;
}
@media (prefers-color-scheme: dark) {
  :root {
    --bg: #171816;
    --panel: #20221f;
    --text: #f1eee6;
    --muted: #b9b3a8;
    --line: #42453e;
    --accent: #7ed6c1;
    --code: #292c27;
  }
}
* { box-sizing: border-box; }
body {
  margin: 0;
  background: var(--bg);
  color: var(--text);
  font: 16px/1.6 ui-sans-serif, system-ui, sans-serif;
}
a { color: var(--accent); }
.site-header {
  border-bottom: 1px solid var(--line);
  padding: .9rem max(1.2rem, calc((100vw - 72rem) / 2));
}
main { max-width: 72rem; margin: 0 auto; padding: 3rem 1.2rem 5rem; }
h1 { font-size: clamp(2rem, 5vw, 3.8rem); line-height: 1.05; margin: .2rem 0 1.5rem; }
h2 { line-height: 1.2; }
.eyebrow, .kind { color: var(--muted); font-size: .78rem; letter-spacing: .12em; text-transform: uppercase; }
.module-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(17rem, 1fr)); gap: 1rem; list-style: none; padding: 0; }
.module-card, .symbol { background: var(--panel); border: 1px solid var(--line); border-radius: .55rem; padding: 1.1rem 1.25rem; }
.module-card > a { font-weight: 700; }
.module-card p { color: var(--muted); }
.symbol-count { color: var(--muted); float: right; font-size: .85rem; }
.symbols { display: grid; gap: 1rem; margin-top: 2rem; }
.symbol h2 { margin: .1rem 0 .7rem; }
pre { background: var(--code); border-radius: .35rem; overflow-x: auto; padding: .85rem; }
code { font-family: ui-monospace, SFMono-Regular, Consolas, monospace; }
.doc { white-space: normal; }
.empty { color: var(--muted); font-style: italic; }
.search-label { display: block; font-weight: 650; margin-bottom: .35rem; }
#symbol-search { border: 1px solid var(--line); border-radius: .4rem; font: inherit; padding: .7rem .8rem; width: min(100%, 38rem); }
.search-results { background: var(--panel); border: 1px solid var(--line); border-radius: .4rem; list-style: none; margin: .4rem 0 2rem; max-width: 38rem; padding: .4rem; }
.search-results li { border-bottom: 1px solid var(--line); padding: .45rem; }
.search-results li:last-child { border-bottom: 0; }
.search-results small { color: var(--muted); display: block; }
.modules-heading { margin-top: 2.5rem; }
"""


@query(key="pyinc-docs:render-search-v1")
def render_search(db: Database) -> bytes:
    del db
    return b"""(() => {
  const input = document.querySelector('#symbol-search');
  const list = document.querySelector('#search-results');
  if (!input || !list) return;
  let symbols = [];
  fetch('symbols.json')
    .then((response) => response.ok ? response.json() : Promise.reject(new Error('search index')))
    .then((payload) => { symbols = Array.isArray(payload.symbols) ? payload.symbols : []; })
    .catch(() => { symbols = []; });
  input.addEventListener('input', () => {
    const needle = input.value.trim().toLocaleLowerCase();
    list.replaceChildren();
    if (!needle) { list.hidden = true; return; }
    const matches = symbols.filter((item) =>
      `${item.qualified_name} ${item.summary} ${item.kind}`.toLocaleLowerCase().includes(needle)
    ).slice(0, 30);
    for (const item of matches) {
      const row = document.createElement('li');
      const link = document.createElement('a');
      const detail = document.createElement('small');
      link.href = item.url;
      link.textContent = item.qualified_name;
      detail.textContent = `${item.kind}${item.summary ? ` - ${item.summary}` : ''}`;
      row.append(link, detail);
      list.append(row);
    }
    list.hidden = false;
  });
})();
"""


__all__ = [
    "configured_title",
    "module_index_record",
    "render_index",
    "render_module",
    "render_search",
    "render_style",
    "render_symbols_json",
    "symbol_records",
]
