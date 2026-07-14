# Compiler Pipeline

The implementation is an explicit query pipeline:

```text
directory entries
    -> decoded source
    -> module API
    -> export surface and workspace index
    -> linked module model
    -> rendered module, index, and search outputs
    -> action reconciliation
```

Each cached query uses a stable explicit key and returns tuple-only payloads.
Project settings are supplied through a keyed `Input`. Source bytes are read
with `BinaryFileResource`; directory names and entry types come from an
application-owned public `Resource` that does not follow links. The database
runs in strict mode. Only documented names imported from the top-level `pyinc`
package are used.

## 1. Directory entries

The directory resource reports sorted entry names and entry kinds without
following them. Discovery validates regular-package continuity, portable module
names, unique identities, and path containment before returning the module
inventory.

Changing a file's contents does not change this query. Adding, removing, or
renaming a module does.

## 2. Decoded source

`BinaryFileResource` tracks raw source bytes. The decoding query applies PEP 263
and returns decoded source text or a deterministic compiler diagnostic.

Any byte edit executes this query. If the decoded text is unchanged, its value
backdates and parsing stays green.

## 3. Module API

Static analysis extracts only the successful public API payload: module
docstring, public definitions, member kinds, signatures, annotations,
docstrings, explicit imports, supported exports, and warnings. Implementation
bodies and source positions are deliberately absent.

This boundary is where formatting, comments, private bodies, and
implementation-only changes backdate. Downstream render queries do not run for
an API-equivalent edit.

## 4. Export surface and workspace index

Per-module export selectors expose public names and direct targets as sorted
tuples. A workspace composition query assembles that surface for index
consumers, while annotation linking uses per-module and per-name selectors to
avoid unrelated fan-out and import cycles.

An added or removed public symbol changes this layer. An unrelated private edit
does not.

## 5. Linked module model

One query per module resolves same-module annotations, explicit one-hop local
imports, `TYPE_CHECKING` imports, and supported explicit re-exports. External or
unresolved fragments remain plain text.

The per-module key keeps a local docstring or signature edit from forcing every
module page to render. A changed link target reaches only modules whose linked
models depend on it.

## 6. Rendered outputs

Rendering produces complete immutable `(path, bytes)` payloads for:

- `index.html`;
- `modules/<module>.html` for every discovered module;
- `symbols.json` with schema version 1 and sorted records;
- `assets/style.css`;
- `assets/search.js`.

The project title is an input to every page that displays it. Changing the
title intentionally fans out across those render nodes. Static assets remain
reusable.

## 7. Reconciliation

The action is identified as `pyinc-docs/site-v1`. It constructs public `Output`
values from the entire desired payload only after compilation succeeds. The action
ledger lives under cache state and is keyed by the resolved output root, so the
generated site contains no hidden ownership data.

`build` reconciles; `plan` calls the same action's dry-run path. Results use five
categories:

| Category | Meaning |
|---|---|
| `created` | A desired path did not exist. |
| `updated` | A compiler-owned path had an older desired value. |
| `repaired` | Desired bytes were unchanged but the on-disk file was tampered with. |
| `deleted` | A previously owned path is no longer desired. |
| `unchanged` | The owned path already contains the desired bytes. |

## Edit-decision guide

| Edit | Expected query behavior | Expected action behavior |
|---|---|---|
| Comment, formatting, or private body | Decode/analysis executes; public API backdates; render reuses | All unchanged |
| Public docstring or signature | Affected API/link/render nodes execute | Affected pages and search data update |
| Public symbol add/remove | Workspace and affected links execute | Page/index/search update |
| One-hop import target change | Dependent linked models execute | Dependent pages update |
| Title change | Analysis reuses; title-dependent render fans out | Displayed pages update |
| Module add/remove | Discovery and workspace execute | Page created/deleted; index/search update |
| Generated-file tamper | Compiler queries reuse | Tampered path repaired |

After every case, a warm output tree must match a build made with a fresh
database and empty output root byte-for-byte. Query decisions and action
categories are asserted; elapsed timings are informational.
