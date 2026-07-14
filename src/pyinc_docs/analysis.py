"""Static package discovery, API extraction, exports, and annotation links."""

from __future__ import annotations

import ast
import codecs
import keyword
import unicodedata
from collections.abc import Iterable

from pyinc import Database, Input, query

from .errors import CompilationError
from .models import (
    AnnotationReference,
    ExportPayload,
    ImportPayload,
    LayoutPayload,
    LinkedModulePayload,
    LinkedSymbolPayload,
    ModuleApiPayload,
    ModuleRecord,
    SymbolPayload,
    WorkspaceIndexPayload,
)
from .resources import MISSING_SOURCE_BYTES, DirectoryEntriesResource, SourceBinaryFileResource

PROJECT_CONFIG = Input[tuple[str, str]]("pyinc-docs/project-configuration-v1")

_DIRECTORIES = DirectoryEntriesResource()
_SOURCE_FILES = SourceBinaryFileResource()
_WINDOWS_RESERVED = frozenset(
    {
        "aux",
        "con",
        "conin$",
        "conout$",
        "nul",
        "prn",
        *(f"com{number}" for number in range(1, 10)),
        *(f"lpt{number}" for number in range(1, 10)),
    }
)


def _summary(docstring: str) -> str:
    lines: list[str] = []
    for line in docstring.strip().split("\n"):
        if not line.strip():
            if lines:
                break
            continue
        lines.append(line)
    if lines:
        return " ".join(" ".join(lines).split())
    return ""


def _cookie_encoding(line: bytes) -> str | None:
    stripped = line.lstrip(b" \t\f")
    if not stripped.startswith(b"#"):
        return None
    marker = stripped.find(b"coding")
    while marker >= 0:
        cursor = marker + len(b"coding")
        if cursor < len(stripped) and stripped[cursor : cursor + 1] in {b":", b"="}:
            cursor += 1
            while cursor < len(stripped) and stripped[cursor : cursor + 1] in {b" ", b"\t"}:
                cursor += 1
            end = cursor
            allowed = b"abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_ ."
            while end < len(stripped) and stripped[end] in allowed and stripped[end] != 32:
                end += 1
            raw = stripped[cursor:end]
            if raw:
                try:
                    return raw.decode("ascii")
                except UnicodeDecodeError:
                    return None
        marker = stripped.find(b"coding", marker + 1)
    return None


def _normalize_encoding(name: str) -> str:
    normalized = name[:12].lower().replace("_", "-")
    if normalized == "utf-8" or normalized.startswith("utf-8-"):
        return "utf-8"
    if normalized in {"latin-1", "iso-8859-1", "iso-latin-1"} or normalized.startswith(
        ("latin-1-", "iso-8859-1-", "iso-latin-1-")
    ):
        return "iso-8859-1"
    return name


def _detect_encoding(raw: bytes) -> str:
    bom = raw.startswith(codecs.BOM_UTF8)
    content = raw[len(codecs.BOM_UTF8) :] if bom else raw
    lines = content.splitlines(keepends=True)
    first = lines[0] if lines else b""
    cookie = _cookie_encoding(first)
    if cookie is None and (
        not first.strip(b" \t\f\r\n") or first.lstrip(b" \t\f").startswith(b"#")
    ):
        cookie = _cookie_encoding(lines[1] if len(lines) > 1 else b"")
    if cookie is not None:
        normalized = _normalize_encoding(cookie)
        codecs.lookup(normalized)
        if bom and normalized != "utf-8":
            raise SyntaxError("encoding problem: UTF-8 BOM with non-UTF-8 coding cookie")
        return "utf-8-sig" if bom else normalized
    return "utf-8-sig" if bom else "utf-8"


def _identifier_start(character: str) -> bool:
    return character == "_" or character.isidentifier()


def _identifier_continue(character: str) -> bool:
    return bool(character) and (character == "_" or f"A{character}".isidentifier())


def _annotation_references(text: str, base: int) -> tuple[AnnotationReference, ...]:
    references: list[AnnotationReference] = []
    index = 0
    while index < len(text):
        character = text[index]
        previous = text[index - 1] if index else ""
        if not _identifier_start(character) or previous == "." or _identifier_continue(previous):
            index += 1
            continue
        start = index
        while True:
            index += 1
            while index < len(text) and _identifier_continue(text[index]):
                index += 1
            if index + 1 < len(text) and text[index] == "." and _identifier_start(text[index + 1]):
                index += 1
                continue
            break
        references.append((base + start, base + index, text[start:index]))
    return tuple(references)


def _docstring(
    node: ast.AsyncFunctionDef | ast.FunctionDef | ast.ClassDef | ast.Module,
) -> tuple[str, str]:
    value = ast.get_docstring(node, clean=True) or ""
    normalized = value.replace("\r\n", "\n").replace("\r", "\n")
    return normalized, _summary(normalized)


def _valid_module_part(name: str) -> bool:
    if not name.isascii() or not name.isidentifier() or keyword.iskeyword(name):
        return False
    return name.split(".", 1)[0].casefold() not in _WINDOWS_RESERVED


def _module_page_key(module: str) -> str:
    return unicodedata.normalize("NFC", f"{module}.html").casefold()


@query(key="pyinc-docs:directory-entries-v1")
def directory_entries(db: Database, path: str) -> tuple[str, tuple[tuple[str, str], ...]]:
    """Return the tracked no-follow snapshot for one directory path."""
    return _DIRECTORIES.read(db, path)


def _directory_map(db: Database, path: str, *, context: str) -> dict[str, str]:
    status, entries = directory_entries(db, path)
    if status == "missing":
        raise CompilationError(f"{context} does not exist: {path}")
    if status == "symlink":
        raise CompilationError(f"source-tree symbolic link is not allowed: {path}")
    if status != "directory":
        raise CompilationError(f"{context} is not a regular directory: {path}")

    result: dict[str, str] = {}
    portable: dict[str, str] = {}
    for name, kind in entries:
        key = unicodedata.normalize("NFC", name).casefold()
        previous = portable.get(key)
        if previous is not None:
            raise CompilationError(
                f"portable source-path collision in {path}: {previous!r} and {name!r}"
            )
        portable[key] = name
        result[name] = kind
        if kind == "symlink":
            raise CompilationError(f"source-tree symbolic link is not allowed: {path}/{name}")
        if kind == "other":
            raise CompilationError(f"source-tree special file is not allowed: {path}/{name}")
    return result


def _scan_nonpackage(db: Database, path: str, relative: str) -> None:
    entries = _directory_map(db, path, context=f"source directory {relative!r}")
    for name, kind in sorted(entries.items()):
        child = f"{path}/{name}"
        child_relative = f"{relative}/{name}"
        if kind == "directory":
            if name == "__pycache__":
                continue
            _scan_nonpackage(db, child, child_relative)
        elif kind == "file" and name.endswith(".py"):
            raise CompilationError(f"namespace-package gap before Python source: {child_relative}")


@query(key="pyinc-docs:workspace-layout-v1")
def workspace_layout(db: Database, source: str) -> LayoutPayload:
    """Discover a regular package tree and assign deterministic module identities."""
    # Keep the resource-backed selector as a direct captured query. Nested
    # traversal uses the same query object through helpers, and this direct
    # edge lets a fresh process prove the checkpoint dependency before running
    # the layout body.
    directory_entries(db, source)
    root_name = source.rstrip("/\\").rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    if not _valid_module_part(root_name):
        raise CompilationError(
            f"source package directory must be a portable ASCII module name: {root_name!r}"
        )

    records: list[ModuleRecord] = []

    def walk(path: str, module: str, relative: str) -> None:
        entries = _directory_map(db, path, context=f"package directory {relative!r}")
        if entries.get("__init__.py") != "file":
            raise CompilationError(f"regular package is missing {relative}/__init__.py")
        records.append((module, f"{path}/__init__.py", True))

        for name, kind in sorted(entries.items()):
            if name == "__init__.py":
                continue
            child = f"{path}/{name}"
            child_relative = f"{relative}/{name}"
            if kind == "directory":
                if name == "__pycache__":
                    continue
                child_entries = _directory_map(
                    db, child, context=f"source directory {child_relative!r}"
                )
                if child_entries.get("__init__.py") == "file":
                    if not _valid_module_part(name):
                        raise CompilationError(
                            f"subpackage name is not a portable ASCII module name: {child_relative}"
                        )
                    walk(child, f"{module}.{name}", child_relative)
                else:
                    _scan_nonpackage(db, child, child_relative)
                continue
            if kind != "file" or not name.endswith(".py"):
                continue
            stem = name[:-3]
            if not _valid_module_part(stem):
                raise CompilationError(
                    f"module file name is not a portable ASCII module name: {child_relative}"
                )
            records.append((f"{module}.{stem}", child, False))

    walk(source, root_name, root_name)

    by_identity: dict[str, ModuleRecord] = {}
    by_page: dict[str, ModuleRecord] = {}
    for record in records:
        module = record[0]
        identity = unicodedata.normalize("NFC", module).casefold()
        previous = by_identity.get(identity)
        if previous is not None:
            raise CompilationError(f"duplicate module identity: {previous[0]!r} and {module!r}")
        page = _module_page_key(module)
        page_previous = by_page.get(page)
        if page_previous is not None:
            raise CompilationError(
                f"generated module-page collision: {page_previous[0]!r} and {module!r}"
            )
        if len(f"{module}.html".encode("ascii")) > 240:
            raise CompilationError(f"generated module page name is too long: {module!r}")
        by_identity[identity] = record
        by_page[page] = record

    return tuple(sorted(records)), ()


@query(key="pyinc-docs:module-record-v1")
def module_record(db: Database, source: str, module: str) -> ModuleRecord:
    records, _warnings = workspace_layout(db, source)
    for record in records:
        if record[0] == module:
            return record
    raise CompilationError(f"module {module!r} is not present below {source}")


@query(key="pyinc-docs:decoded-source-v1")
def decoded_source(db: Database, source: str, module: str) -> tuple[str, str]:
    """Decode one module with Python's PEP 263 rules."""
    records, _warnings = workspace_layout(db, source)
    path = next((record[1] for record in records if record[0] == module), "")
    if not path:
        return "removed", ""
    try:
        raw = _SOURCE_FILES.read(db, path)
        if raw == MISSING_SOURCE_BYTES:
            raise CompilationError(f"source file disappeared while reading {module}: {path}")
        encoding = _detect_encoding(raw)
        text = raw.decode(encoding)
    except (LookupError, SyntaxError, UnicodeDecodeError) as error:
        raise CompilationError(f"cannot decode {module}: {error}") from error
    except FileNotFoundError as error:
        raise CompilationError(f"source file disappeared while reading {module}: {path}") from error
    return encoding, text


def _target_names(target: ast.expr) -> tuple[str, ...]:
    if isinstance(target, ast.Name):
        return (target.id,)
    if isinstance(target, (ast.Tuple, ast.List)):
        return tuple(name for item in target.elts for name in _target_names(item))
    return ()


def _is_type_checking_test(node: ast.expr) -> bool:
    return (isinstance(node, ast.Name) and node.id == "TYPE_CHECKING") or (
        isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id == "typing"
        and node.attr == "TYPE_CHECKING"
    )


def _relative_import_target(
    current_module: str, is_package: bool, module: str | None, level: int
) -> str:
    if level == 0:
        return module or ""
    package = current_module if is_package else current_module.rpartition(".")[0]
    parts = package.split(".") if package else []
    upward = level - 1
    if upward >= len(parts):
        return ""
    base = parts[: len(parts) - upward]
    if module:
        base.extend(module.split("."))
    return ".".join(base)


def _imports_in(
    statements: Iterable[ast.stmt],
    *,
    current_module: str,
    is_package: bool,
    type_only: bool,
) -> tuple[list[ImportPayload], list[str]]:
    imports: list[ImportPayload] = []
    warnings: list[str] = []
    for statement in statements:
        if isinstance(statement, ast.ImportFrom):
            target_module = _relative_import_target(
                current_module, is_package, statement.module, statement.level
            )
            for alias in statement.names:
                if alias.name == "*":
                    warnings.append(f"{current_module}: wildcard import is ignored for API linking")
                    continue
                bound = alias.asname or alias.name
                imports.append((bound, "symbol", target_module, alias.name, type_only))
        elif isinstance(statement, ast.Import):
            for alias in statement.names:
                bound = alias.asname or alias.name.split(".", 1)[0]
                imports.append((bound, "module", alias.name, "", type_only))
        elif isinstance(statement, ast.If) and _is_type_checking_test(statement.test):
            nested, nested_warnings = _imports_in(
                statement.body,
                current_module=current_module,
                is_package=is_package,
                type_only=True,
            )
            imports.extend(nested)
            warnings.extend(nested_warnings)
    return imports, warnings


class _AllMutationVisitor(ast.NodeVisitor):
    def __init__(self) -> None:
        self.touched = False

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        if node.name == "__all__":
            self.touched = True

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        if node.name == "__all__":
            self.touched = True

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        if node.name == "__all__":
            self.touched = True

    def visit_Lambda(self, node: ast.Lambda) -> None:
        del node

    def visit_Import(self, node: ast.Import) -> None:
        if any((alias.asname or alias.name.split(".", 1)[0]) == "__all__" for alias in node.names):
            self.touched = True

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if any((alias.asname or alias.name) == "__all__" for alias in node.names):
            self.touched = True

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
        if node.name == "__all__":
            self.touched = True
        self.generic_visit(node)

    def visit_Name(self, node: ast.Name) -> None:
        if node.id == "__all__" and isinstance(node.ctx, (ast.Store, ast.Del)):
            self.touched = True

    def visit_Call(self, node: ast.Call) -> None:
        if any(isinstance(child, ast.Name) and child.id == "__all__" for child in ast.walk(node)):
            self.touched = True
        self.generic_visit(node)


def _static_all(tree: ast.Module, module: str) -> tuple[str, tuple[str, ...], list[str]]:
    definitions: list[ast.expr | None] = []
    dynamic_touch = False
    for statement in tree.body:
        if isinstance(statement, ast.Assign):
            touched = any(
                isinstance(node, ast.Name) and node.id == "__all__"
                for target in statement.targets
                for node in ast.walk(target)
            )
            if touched:
                exact = (
                    len(statement.targets) == 1
                    and isinstance(statement.targets[0], ast.Name)
                    and statement.targets[0].id == "__all__"
                )
                definitions.append(statement.value if exact else None)
            continue
        if isinstance(statement, ast.AnnAssign):
            touched = any(
                isinstance(node, ast.Name) and node.id == "__all__"
                for node in ast.walk(statement.target)
            )
            if touched:
                exact = isinstance(statement.target, ast.Name) and statement.target.id == "__all__"
                definitions.append(statement.value if exact else None)
            continue

        visitor = _AllMutationVisitor()
        visitor.visit(statement)
        dynamic_touch = dynamic_touch or visitor.touched

    if not definitions and not dynamic_touch:
        return "absent", (), []
    if len(definitions) != 1 or dynamic_touch:
        return "dynamic", (), [f"{module}: dynamic __all__; using public-name fallback"]
    value = definitions[0]
    if not isinstance(value, (ast.List, ast.Tuple)) or any(
        not isinstance(item, ast.Constant) or not isinstance(item.value, str) for item in value.elts
    ):
        return "dynamic", (), [f"{module}: dynamic __all__; using public-name fallback"]

    names: list[str] = []
    warnings: list[str] = []
    for item in value.elts:
        assert isinstance(item, ast.Constant) and isinstance(item.value, str)
        if item.value in names:
            warnings.append(f"{module}: duplicate __all__ name {item.value!r} is ignored")
        else:
            names.append(item.value)
    return "static", tuple(names), warnings


class _Signature:
    def __init__(self) -> None:
        self.parts: list[str] = []
        self.length = 0
        self.references: list[AnnotationReference] = []

    def add(self, text: str) -> None:
        self.parts.append(text)
        self.length += len(text)

    def annotation(self, node: ast.expr) -> None:
        text = ast.unparse(node)
        base = self.length
        self.add(text)
        self.references.extend(_annotation_references(text, base))

    def finish(self) -> tuple[str, tuple[AnnotationReference, ...]]:
        return "".join(self.parts), tuple(self.references)


def _add_argument(
    builder: _Signature, argument: ast.arg, default: ast.expr | None, prefix: str = ""
) -> None:
    builder.add(f"{prefix}{argument.arg}")
    if argument.annotation is not None:
        builder.add(": ")
        builder.annotation(argument.annotation)
    if default is not None:
        builder.add(" = ")
        builder.add(ast.unparse(default))


def _callable_signature(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    *,
    display_name: str,
    drop_first: bool,
    include_def: bool,
) -> tuple[str, tuple[AnnotationReference, ...]]:
    builder = _Signature()
    if include_def:
        if isinstance(node, ast.AsyncFunctionDef):
            builder.add("async ")
        builder.add(f"def {display_name}")
    else:
        builder.add(display_name)
    builder.add("(")

    positional = list(node.args.posonlyargs) + list(node.args.args)
    defaults: list[ast.expr | None] = [None] * (len(positional) - len(node.args.defaults))
    defaults.extend(node.args.defaults)
    if drop_first and positional:
        positional = positional[1:]
        defaults = defaults[1:]

    wrote = False
    remaining_posonly = max(
        0, len(node.args.posonlyargs) - (1 if drop_first and node.args.posonlyargs else 0)
    )
    for index, (argument, default) in enumerate(zip(positional, defaults, strict=True)):
        if wrote:
            builder.add(", ")
        _add_argument(builder, argument, default)
        wrote = True
        if remaining_posonly and index + 1 == remaining_posonly:
            builder.add(", /")

    if node.args.vararg is not None:
        if wrote:
            builder.add(", ")
        _add_argument(builder, node.args.vararg, None, "*")
        wrote = True
    elif node.args.kwonlyargs:
        if wrote:
            builder.add(", ")
        builder.add("*")
        wrote = True

    for argument, default in zip(node.args.kwonlyargs, node.args.kw_defaults, strict=True):
        if wrote:
            builder.add(", ")
        _add_argument(builder, argument, default)
        wrote = True
    if node.args.kwarg is not None:
        if wrote:
            builder.add(", ")
        _add_argument(builder, node.args.kwarg, None, "**")
    builder.add(")")
    if node.returns is not None:
        builder.add(" -> ")
        builder.annotation(node.returns)
    return builder.finish()


def _decorator_tail(node: ast.expr) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def _member_symbol(
    module: str,
    class_name: str,
    node: ast.FunctionDef | ast.AsyncFunctionDef,
) -> SymbolPayload | None:
    decorators = tuple(_decorator_tail(item) for item in node.decorator_list)
    if "setter" in decorators or "deleter" in decorators:
        return None
    if node.name == "__init__":
        kind = "constructor"
        display = class_name
        drop_first = True
        include_def = False
    elif node.name.startswith("_"):
        return None
    elif "property" in decorators:
        kind = "property"
        builder = _Signature()
        builder.add(node.name)
        if node.returns is not None:
            builder.add(": ")
            builder.annotation(node.returns)
        signature, references = builder.finish()
        doc, summary = _docstring(node)
        qualified = f"{module}.{class_name}.{node.name}"
        return node.name, qualified, kind, signature, doc, summary, references
    elif "staticmethod" in decorators:
        kind = "staticmethod"
        display = node.name
        drop_first = False
        include_def = True
    elif "classmethod" in decorators:
        kind = "classmethod"
        display = node.name
        drop_first = True
        include_def = True
    else:
        kind = "method"
        display = node.name
        drop_first = True
        include_def = True

    signature, references = _callable_signature(
        node, display_name=display, drop_first=drop_first, include_def=include_def
    )
    doc, summary = _docstring(node)
    qualified_name = (
        f"{module}.{class_name}.__init__"
        if kind == "constructor"
        else f"{module}.{class_name}.{node.name}"
    )
    return node.name, qualified_name, kind, signature, doc, summary, references


def _class_symbols(module: str, node: ast.ClassDef) -> tuple[SymbolPayload, ...]:
    builder = _Signature()
    builder.add(f"class {node.name}")
    arguments = list(node.bases)
    if arguments or node.keywords:
        builder.add("(")
        wrote = False
        for base in arguments:
            if wrote:
                builder.add(", ")
            builder.annotation(base)
            wrote = True
        for item in node.keywords:
            if wrote:
                builder.add(", ")
            if item.arg is None:
                builder.add("**")
            else:
                builder.add(f"{item.arg}=")
            builder.annotation(item.value)
            wrote = True
        builder.add(")")
    signature, references = builder.finish()
    doc, summary = _docstring(node)
    symbols: list[SymbolPayload] = [
        (node.name, f"{module}.{node.name}", "class", signature, doc, summary, references)
    ]
    by_name: dict[str, SymbolPayload] = {}
    for statement in node.body:
        if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)):
            member = _member_symbol(module, node.name, statement)
            if member is not None:
                by_name[member[1]] = member
    symbols.extend(by_name[name] for name in sorted(by_name))
    return tuple(symbols)


def _runtime_import_bindings(imports: Iterable[ImportPayload]) -> dict[str, ImportPayload]:
    bindings: dict[str, ImportPayload] = {}
    for item in imports:
        if not item[4]:
            bindings[item[0]] = item
    return bindings


@query(key="pyinc-docs:module-api-v1")
def module_api(db: Database, source: str, module: str) -> ModuleApiPayload:
    """Extract the successful public API without bodies or source positions."""
    encoding, text = decoded_source(db, source, module)
    if encoding == "removed":
        return module, "", "", (), (), (), ()
    _record_module, _path, is_package = module_record(db, source, module)
    try:
        tree = ast.parse(text, filename=f"<{module}>", type_comments=True)
    except (SyntaxError, ValueError) as error:
        message = getattr(error, "msg", str(error))
        line = getattr(error, "lineno", None)
        suffix = f" at line {line}" if line is not None else ""
        raise CompilationError(f"cannot parse {module}{suffix}: {message}") from error

    imports, warnings = _imports_in(
        tree.body, current_module=module, is_package=is_package, type_only=False
    )
    all_kind, explicit_names, all_warnings = _static_all(tree, module)
    warnings.extend(all_warnings)

    definitions: dict[str, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef] = {}
    runtime_bindings = _runtime_import_bindings(imports)
    for statement in tree.body:
        if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            definitions[statement.name] = statement
            runtime_bindings.pop(statement.name, None)
        elif isinstance(statement, (ast.Import, ast.ImportFrom)):
            direct, _ignored = _imports_in(
                (statement,), current_module=module, is_package=is_package, type_only=False
            )
            for item in direct:
                runtime_bindings[item[0]] = item
                definitions.pop(item[0], None)
        elif isinstance(statement, ast.Assign):
            for target in statement.targets:
                for name in _target_names(target):
                    if name != "__all__":
                        definitions.pop(name, None)
                        runtime_bindings.pop(name, None)
        elif isinstance(statement, ast.AnnAssign):
            for name in _target_names(statement.target):
                if name != "__all__":
                    definitions.pop(name, None)
                    runtime_bindings.pop(name, None)

    if all_kind == "static":
        public_names = explicit_names
    else:
        public_names = tuple(sorted(name for name in definitions if not name.startswith("_")))

    symbols: list[SymbolPayload] = []
    accepted_exports: list[str] = []
    root_package = module.split(".", 1)[0]
    for name in sorted(public_names):
        definition = definitions.get(name)
        if isinstance(definition, (ast.FunctionDef, ast.AsyncFunctionDef)):
            signature, references = _callable_signature(
                definition, display_name=name, drop_first=False, include_def=True
            )
            doc, summary = _docstring(definition)
            symbols.append(
                (name, f"{module}.{name}", "function", signature, doc, summary, references)
            )
            accepted_exports.append(name)
            continue
        if isinstance(definition, ast.ClassDef):
            symbols.extend(_class_symbols(module, definition))
            accepted_exports.append(name)
            continue
        binding = runtime_bindings.get(name)
        if all_kind == "static" and binding is not None:
            _bound, form, target_module, target_name, _type_only = binding
            local_target = target_module == root_package or target_module.startswith(
                f"{root_package}."
            )
            if form == "symbol" and target_name and local_target:
                signature = f"from {target_module} import {target_name}"
                symbols.append((name, f"{module}.{name}", "reexport", signature, "", "", ()))
                accepted_exports.append(name)
                continue
        if all_kind == "static":
            warnings.append(f"{module}: __all__ name {name!r} is not a supported local symbol")

    module_doc, module_summary = _docstring(tree)
    return (
        module,
        module_doc,
        module_summary,
        tuple(sorted(symbols, key=lambda item: (item[1], item[2]))),
        tuple(sorted(set(imports))),
        tuple(sorted(accepted_exports)),
        tuple(sorted(set(warnings))),
    )


@query(key="pyinc-docs:module-export-surface-v1")
def module_export_surface(db: Database, source: str, module: str) -> tuple[ExportPayload, ...]:
    api = module_api(db, source, module)
    _name, _doc, _summary_text, symbols, imports, exports, _warnings = api
    runtime = _runtime_import_bindings(imports)
    by_qualified = {item[1]: item for item in symbols}
    result: list[ExportPayload] = []
    for name in exports:
        local = by_qualified.get(f"{module}.{name}")
        if local is not None and local[2] != "reexport":
            result.append((name, local[2], module, name))
            continue
        binding = runtime.get(name)
        if binding is not None and binding[1] == "symbol":
            result.append((name, "reexport", binding[2], binding[3]))
    return tuple(sorted(result))


@query(key="pyinc-docs:direct-export-anchor-v1")
def direct_export_anchor(
    db: Database, source: str, module: str, name: str
) -> tuple[str, str] | tuple[()]:
    try:
        surface = module_export_surface(db, source, module)
    except CompilationError:
        return ()
    for public_name, kind, target_module, target_name in surface:
        if public_name == name and kind != "reexport":
            return target_module, target_name
    return ()


@query(key="pyinc-docs:one-hop-export-anchor-v1")
def one_hop_export_anchor(
    db: Database, source: str, module: str, name: str
) -> tuple[str, str] | tuple[()]:
    try:
        surface = module_export_surface(db, source, module)
    except CompilationError:
        return ()
    for public_name, kind, target_module, target_name in surface:
        if public_name != name:
            continue
        if kind != "reexport":
            return target_module, target_name
        return direct_export_anchor(db, source, target_module, target_name)
    return ()


def _annotation_target(
    db: Database,
    source: str,
    module: str,
    token: str,
    imports: tuple[ImportPayload, ...],
) -> tuple[str, str] | tuple[()]:
    pieces = token.split(".")
    if len(pieces) == 1:
        local = one_hop_export_anchor(db, source, module, token)
        if local:
            return local

    candidates: set[tuple[str, str]] = set()
    for bound, form, target_module, imported_name, _type_only in imports:
        if pieces[0] != bound:
            continue
        if form == "symbol":
            if len(pieces) == 1:
                target = direct_export_anchor(db, source, target_module, imported_name)
                if target:
                    candidates.add(target)
            elif len(pieces) == 2:
                possible_module = f"{target_module}.{imported_name}"
                target = direct_export_anchor(db, source, possible_module, pieces[1])
                if target:
                    candidates.add(target)
        elif form == "module":
            if len(pieces) == 2:
                target = direct_export_anchor(db, source, target_module, pieces[1])
                if target:
                    candidates.add(target)
            elif len(pieces) > 2 and target_module.endswith(".".join(pieces[1:-1])):
                target = direct_export_anchor(db, source, target_module, pieces[-1])
                if target:
                    candidates.add(target)
    if len(candidates) == 1:
        return next(iter(candidates))
    return ()


def _module_url(module: str, qualified_name: str) -> str:
    return f"{module}.html#{qualified_name}"


@query(key="pyinc-docs:linked-module-model-v1")
def linked_module_model(db: Database, source: str, module: str) -> LinkedModulePayload:
    api = module_api(db, source, module)
    _name, doc, summary, symbols, imports, _exports, api_warnings = api
    linked: list[LinkedSymbolPayload] = []
    warnings = list(api_warnings)
    runtime = _runtime_import_bindings(imports)
    for symbol in symbols:
        name, qualified, kind, signature, symbol_doc, symbol_summary, references = symbol
        if kind == "reexport":
            binding = runtime.get(name)
            export_target: tuple[str, str] | tuple[()] = ()
            if binding is not None:
                export_target = direct_export_anchor(db, source, binding[2], binding[3])
            if not export_target:
                warnings.append(
                    f"{module}: re-export {name!r} does not resolve to a direct local symbol"
                )
                continue
            assert binding is not None
            target_url = _module_url(export_target[0], f"{export_target[0]}.{export_target[1]}")
            start = signature.rfind(binding[3])
            links = ((start, start + len(binding[3]), target_url),) if start >= 0 else ()
            linked.append((name, qualified, kind, signature, symbol_doc, symbol_summary, links))
            continue

        links_list: list[tuple[int, int, str]] = []
        for start, end, token in references:
            annotation_target = _annotation_target(db, source, module, token, imports)
            if annotation_target:
                target_url = _module_url(
                    annotation_target[0], f"{annotation_target[0]}.{annotation_target[1]}"
                )
                links_list.append((start, end, target_url))
        linked.append(
            (
                name,
                qualified,
                kind,
                signature,
                symbol_doc,
                symbol_summary,
                tuple(sorted(set(links_list))),
            )
        )
    return module, doc, summary, tuple(linked), tuple(sorted(set(warnings)))


@query(key="pyinc-docs:workspace-index-v1")
def workspace_index(db: Database, source: str) -> WorkspaceIndexPayload:
    records, _warnings = workspace_layout(db, source)
    return tuple(
        (module, module_export_surface(db, source, module)) for module, _path, _package in records
    )


@query(key="pyinc-docs:compiler-warnings-v1")
def compiler_warnings(db: Database, source: str) -> tuple[str, ...]:
    return collect_compiler_warnings(db, source)


def collect_compiler_warnings(db: Database, source: str) -> tuple[str, ...]:
    """Collect warnings while keeping dynamic module dispatch outside a cached root."""
    records, layout_warnings = workspace_layout(db, source)
    warnings = list(layout_warnings)
    for module, _path, _package in records:
        linked = linked_module_model(db, source, module)
        warnings.extend(linked[4])
    return tuple(sorted(set(warnings)))


__all__ = [
    "collect_compiler_warnings",
    "compiler_warnings",
    "decoded_source",
    "directory_entries",
    "direct_export_anchor",
    "linked_module_model",
    "module_api",
    "module_export_surface",
    "module_record",
    "one_hop_export_anchor",
    "workspace_index",
    "workspace_layout",
]
