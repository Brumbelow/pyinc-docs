from __future__ import annotations

import codecs
import os
from pathlib import Path

import pytest
from pyinc import Database

from pyinc_docs.analysis import (
    collect_compiler_warnings,
    decoded_source,
    direct_export_anchor,
    linked_module_model,
    module_api,
    module_export_surface,
    module_record,
    one_hop_export_anchor,
    workspace_index,
    workspace_layout,
)
from pyinc_docs.errors import CompilationError
from pyinc_docs.models import (
    LinkedModulePayload,
    LinkedSymbolPayload,
    ModuleApiPayload,
    SymbolPayload,
)


def _database() -> Database:
    return Database(mode="strict")


def _write(root: Path, relative: str, content: str | bytes) -> Path:
    path = root.joinpath(*relative.split("/"))
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding="utf-8")
    return path


def _package(tmp_path: Path, name: str = "sample_pkg", init: str | bytes = "") -> Path:
    root = tmp_path / name
    root.mkdir()
    _write(root, "__init__.py", init)
    return root


def _module_name(root: Path, suffix: str = "") -> str:
    return root.name if not suffix else f"{root.name}.{suffix}"


def _symbol(api: ModuleApiPayload, qualified_name: str) -> SymbolPayload:
    for symbol in api[3]:
        if symbol[1] == qualified_name:
            return symbol
    raise AssertionError(f"symbol not found: {qualified_name}")


def _linked_symbol(linked: LinkedModulePayload, qualified_name: str) -> LinkedSymbolPayload:
    for symbol in linked[3]:
        if symbol[1] == qualified_name:
            return symbol
    raise AssertionError(f"linked symbol not found: {qualified_name}")


def _link_texts(symbol: LinkedSymbolPayload) -> tuple[tuple[str, str], ...]:
    signature = symbol[3]
    return tuple((signature[start:end], url) for start, end, url in symbol[6])


def test_workspace_layout_discovers_regular_packages_and_ignores_non_sources(
    tmp_path: Path,
) -> None:
    root = _package(tmp_path, init='"""Package docs."""\n')
    _write(root, "alpha.py", "def alpha() -> int:\n    return 1\n")
    _write(root, "renderers/__init__.py", '"""Renderer package."""\n')
    _write(root, "renderers/html.py", "class HtmlRenderer:\n    pass\n")
    _write(root, "data/readme.txt", "not Python")
    _write(root, "__pycache__/ignored.py", "def should_not_exist():\n    pass\n")

    source = os.fspath(root)
    records, warnings = workspace_layout(_database(), source)

    assert records == (
        (_module_name(root), f"{source}/__init__.py", True),
        (_module_name(root, "alpha"), f"{source}/alpha.py", False),
        (_module_name(root, "renderers"), f"{source}/renderers/__init__.py", True),
        (_module_name(root, "renderers.html"), f"{source}/renderers/html.py", False),
    )
    assert warnings == ()

    indexed_modules = tuple(module for module, _surface in workspace_index(_database(), source))
    assert indexed_modules == tuple(record[0] for record in records)


def test_workspace_layout_allows_nonpackage_directories_without_python(tmp_path: Path) -> None:
    root = _package(tmp_path)
    _write(root, "assets/nested/theme.css", "body {}")

    records, warnings = workspace_layout(_database(), os.fspath(root))

    assert records == ((_module_name(root), f"{root}/__init__.py", True),)
    assert warnings == ()


@pytest.mark.parametrize(
    ("setup", "message"),
    (
        ("missing", "does not exist"),
        ("file", "is not a regular directory"),
        ("no-init", "regular package is missing"),
    ),
)
def test_workspace_layout_rejects_invalid_source_roots(
    tmp_path: Path, setup: str, message: str
) -> None:
    root = tmp_path / "sample_pkg"
    if setup == "file":
        root.write_text("not a directory", encoding="utf-8")
    elif setup == "no-init":
        root.mkdir()

    with pytest.raises(CompilationError, match=message):
        workspace_layout(_database(), os.fspath(root))


@pytest.mark.parametrize("name", ("bad-name", "naïve"))
def test_workspace_layout_rejects_nonportable_package_names(tmp_path: Path, name: str) -> None:
    root = _package(tmp_path, name=name)

    with pytest.raises(CompilationError, match="portable ASCII module name"):
        workspace_layout(_database(), os.fspath(root))


@pytest.mark.parametrize("relative", ("bad-name.py", "class.py", "naïve.py"))
def test_workspace_layout_rejects_nonportable_module_names(tmp_path: Path, relative: str) -> None:
    root = _package(tmp_path)
    _write(root, relative, "")

    with pytest.raises(CompilationError, match="module file name is not a portable ASCII"):
        workspace_layout(_database(), os.fspath(root))


def test_workspace_layout_rejects_namespace_package_gaps(tmp_path: Path) -> None:
    root = _package(tmp_path)
    _write(root, "missing_init/child.py", "def child():\n    pass\n")

    with pytest.raises(CompilationError, match="namespace-package gap"):
        workspace_layout(_database(), os.fspath(root))


def test_workspace_layout_rejects_duplicate_module_identities(tmp_path: Path) -> None:
    root = _package(tmp_path)
    _write(root, "child.py", "")
    _write(root, "child/__init__.py", "")

    with pytest.raises(CompilationError, match="duplicate module identity"):
        workspace_layout(_database(), os.fspath(root))


def test_workspace_layout_rejects_source_tree_symlinks(tmp_path: Path) -> None:
    root = _package(tmp_path)
    outside = tmp_path / "outside.py"
    outside.write_text("def outside():\n    pass\n", encoding="utf-8")
    link = root / "linked.py"
    try:
        link.symlink_to(outside)
    except OSError:
        pytest.skip("symlink creation is unavailable")

    with pytest.raises(CompilationError, match="symbolic link"):
        workspace_layout(_database(), os.fspath(root))


def test_workspace_layout_rejects_a_symlink_source_root(tmp_path: Path) -> None:
    target = _package(tmp_path, name="target_pkg")
    root = tmp_path / "sample_pkg"
    try:
        root.symlink_to(target, target_is_directory=True)
    except OSError:
        pytest.skip("directory symlink creation is unavailable")

    with pytest.raises(CompilationError, match="symbolic link"):
        workspace_layout(_database(), os.fspath(root))


def test_module_record_rejects_unknown_modules(tmp_path: Path) -> None:
    root = _package(tmp_path)

    with pytest.raises(CompilationError, match="is not present"):
        module_record(_database(), os.fspath(root), _module_name(root, "missing"))


def test_decoded_source_honors_second_line_pep263_cookie(tmp_path: Path) -> None:
    root = _package(tmp_path)
    raw = b'#!/usr/bin/env python\n# coding: latin-1\n"""caf\xe9"""\n'
    _write(root, "encoded.py", raw)

    encoding, text = decoded_source(_database(), os.fspath(root), _module_name(root, "encoded"))

    assert encoding == "iso-8859-1"
    assert '"""café"""' in text


def test_decoded_source_honors_utf8_bom_and_cookie(tmp_path: Path) -> None:
    root = _package(tmp_path)
    raw = codecs.BOM_UTF8 + b"# coding: utf-8\nvalue = '\xcf\x80'\n"
    _write(root, "encoded.py", raw)

    encoding, text = decoded_source(_database(), os.fspath(root), _module_name(root, "encoded"))

    assert encoding == "utf-8-sig"
    assert not text.startswith("\ufeff")
    assert "π" in text


@pytest.mark.parametrize(
    "raw",
    (
        b"# coding: no-such-codec\nvalue = 1\n",
        b"value = '\xff'\n",
        codecs.BOM_UTF8 + b"# coding: latin-1\nvalue = 1\n",
    ),
)
def test_decoded_source_reports_encoding_failures(tmp_path: Path, raw: bytes) -> None:
    root = _package(tmp_path)
    _write(root, "encoded.py", raw)

    with pytest.raises(CompilationError, match=r"cannot decode sample_pkg\.encoded"):
        decoded_source(_database(), os.fspath(root), _module_name(root, "encoded"))


def test_static_all_controls_exports_and_warns_for_duplicates_and_missing_names(
    tmp_path: Path,
) -> None:
    root = _package(tmp_path)
    _write(
        root,
        "api.py",
        '''"""Module summary first line.
Continued summary.

Second paragraph.
"""

__all__ = ("Public", "_private", "Public", "missing")

def Public() -> int:
    """Public summary."""
    return 1

def fallback() -> int:
    return 2

def _private() -> int:
    return 3
''',
    )
    module = _module_name(root, "api")

    api = module_api(_database(), os.fspath(root), module)

    assert api[1].startswith("Module summary first line.")
    assert api[2] == "Module summary first line. Continued summary."
    assert api[5] == ("Public", "_private")
    assert tuple(symbol[0] for symbol in api[3]) == ("Public", "_private")
    assert api[6] == (
        f"{module}: __all__ name 'missing' is not a supported local symbol",
        f"{module}: duplicate __all__ name 'Public' is ignored",
    )


@pytest.mark.parametrize(
    "all_source",
    (
        "__all__ = make_exports()",
        '__all__ = [name for name in ("public",)]',
        '__all__ = ("public",)\n__all__ += ("other",)',
        'if FLAG:\n    __all__ = ("public",)',
        '(__all__ := ("_private",))',
        "import exports as __all__",
        "def __all__():\n    pass",
    ),
)
def test_dynamic_all_warns_and_uses_public_definition_fallback(
    tmp_path: Path, all_source: str
) -> None:
    root = _package(tmp_path)
    _write(
        root,
        "api.py",
        f"""{all_source}

def public() -> int:
    return 1

def other() -> int:
    return 2

def _private() -> int:
    return 3
""",
    )
    module = _module_name(root, "api")

    api = module_api(_database(), os.fspath(root), module)

    assert api[5] == ("other", "public")
    assert api[6] == (f"{module}: dynamic __all__; using public-name fallback",)


def test_function_and_class_local_all_assignments_do_not_change_module_exports(
    tmp_path: Path,
) -> None:
    root = _package(tmp_path)
    _write(
        root,
        "api.py",
        """def public() -> int:
    return 1

def _helper() -> None:
    __all__ = ("local",)
    __all__.append("dynamic")

class _Container:
    __all__ = ("local",)
""",
    )
    module = _module_name(root, "api")

    api = module_api(_database(), os.fspath(root), module)

    assert api[5] == ("public",)
    assert api[6] == ()


def test_functions_classes_signatures_docstrings_and_members(tmp_path: Path) -> None:
    root = _package(tmp_path)
    _write(
        root,
        "api.py",
        '''"""API module."""

__all__ = ("fetch", "Widget")

class Base:
    pass

class Meta(type):
    pass

async def fetch(
    item: "Widget",
    /,
    count: int = 2,
    *values: str,
    flag: bool,
    mode: str = "safe",
    **options: object,
) -> list["Widget"]:
    """Fetch one widget.
    Additional detail.

    A later paragraph.
    """
    raise NotImplementedError

class Widget(Base, metaclass=Meta):
    """A documented widget."""

    def __init__(self, name: str, /, *, enabled: bool = True) -> None:
        """Create a widget."""
        self.name = name

    def render(self, value: int = 1) -> str:
        """Render it."""
        return str(value)

    @staticmethod
    def parse(raw: bytes) -> "Widget":
        raise NotImplementedError

    @classmethod
    def make(cls, name: str) -> "Widget":
        raise NotImplementedError

    @property
    def label(self) -> str:
        """The display label."""
        return self.name

    @label.setter
    def label(self, value: str) -> None:
        self.name = value

    def _hidden(self) -> None:
        pass
''',
    )
    module = _module_name(root, "api")

    api = module_api(_database(), os.fspath(root), module)

    fetch = _symbol(api, f"{module}.fetch")
    assert fetch[2] == "function"
    assert fetch[3] == (
        "async def fetch(item: 'Widget', /, count: int = 2, *values: str, "
        "flag: bool, mode: str = 'safe', **options: object) -> list['Widget']"
    )
    assert fetch[5] == "Fetch one widget. Additional detail."

    widget = _symbol(api, f"{module}.Widget")
    assert widget[2:6] == (
        "class",
        "class Widget(Base, metaclass=Meta)",
        "A documented widget.",
        "A documented widget.",
    )

    constructor = _symbol(api, f"{module}.Widget.__init__")
    assert constructor[0] == "__init__"
    assert constructor[2] == "constructor"
    assert constructor[3] == "Widget(name: str, /, *, enabled: bool = True) -> None"

    assert _symbol(api, f"{module}.Widget.render")[2:4] == (
        "method",
        "def render(value: int = 1) -> str",
    )
    assert _symbol(api, f"{module}.Widget.parse")[2:4] == (
        "staticmethod",
        "def parse(raw: bytes) -> 'Widget'",
    )
    assert _symbol(api, f"{module}.Widget.make")[2:4] == (
        "classmethod",
        "def make(name: str) -> 'Widget'",
    )
    assert _symbol(api, f"{module}.Widget.label")[2:4] == ("property", "label: str")
    qualified = tuple(symbol[1] for symbol in api[3])
    assert qualified.count(f"{module}.Widget.label") == 1
    assert f"{module}.Widget._hidden" not in qualified


def test_same_module_annotations_link_to_public_symbols(tmp_path: Path) -> None:
    root = _package(tmp_path)
    _write(
        root,
        "models.py",
        """__all__ = ("Item", "clone")

class Item:
    pass

def clone(value: Item) -> Item:
    return value
""",
    )
    module = _module_name(root, "models")

    linked = linked_module_model(_database(), os.fspath(root), module)
    clone = _linked_symbol(linked, f"{module}.clone")

    assert _link_texts(clone) == (
        ("Item", f"{module}.html#{module}.Item"),
        ("Item", f"{module}.html#{module}.Item"),
    )


def test_runtime_type_checking_alias_and_module_import_annotations_link_one_hop(
    tmp_path: Path,
) -> None:
    root = _package(tmp_path)
    _write(root, "models.py", '__all__ = ("Item",)\n\nclass Item:\n    pass\n')
    _write(
        root,
        "api.py",
        """from typing import TYPE_CHECKING
from .models import Item as RuntimeItem
from . import models
import external_lib as external

if TYPE_CHECKING:
    from .models import Item as CheckedItem

def convert(
    value: RuntimeItem,
    checked: CheckedItem,
    qualified: models.Item,
    outside: external.Item,
) -> RuntimeItem:
    return value
""",
    )
    source = os.fspath(root)
    module = _module_name(root, "api")

    api = module_api(_database(), source, module)
    assert ("CheckedItem", "symbol", _module_name(root, "models"), "Item", True) in api[4]
    assert ("RuntimeItem", "symbol", _module_name(root, "models"), "Item", False) in api[4]
    assert ("models", "symbol", _module_name(root), "models", False) in api[4]
    assert ("external", "module", "external_lib", "", False) in api[4]

    linked = linked_module_model(_database(), source, module)
    convert = _linked_symbol(linked, f"{module}.convert")
    links = _link_texts(convert)
    target = f"{_module_name(root, 'models')}.html#{_module_name(root, 'models')}.Item"

    assert tuple(text for text, _url in links) == (
        "RuntimeItem",
        "CheckedItem",
        "models.Item",
        "RuntimeItem",
    )
    assert all(url == target for _text, url in links)
    assert "external.Item" in convert[3]
    assert all(text != "external.Item" for text, _url in links)


def test_explicit_local_reexports_are_indexed_and_linked(tmp_path: Path) -> None:
    root = _package(
        tmp_path,
        init='from .models import Item as PublicItem\n\n__all__ = ("PublicItem",)\n',
    )
    _write(root, "models.py", '__all__ = ("Item",)\n\nclass Item:\n    pass\n')
    source = os.fspath(root)
    package = _module_name(root)
    models = _module_name(root, "models")

    api = module_api(_database(), source, package)
    reexport = _symbol(api, f"{package}.PublicItem")
    assert reexport[2:4] == ("reexport", f"from {models} import Item")
    assert module_export_surface(_database(), source, package) == (
        ("PublicItem", "reexport", models, "Item"),
    )
    assert direct_export_anchor(_database(), source, models, "Item") == (models, "Item")
    assert one_hop_export_anchor(_database(), source, package, "PublicItem") == (
        models,
        "Item",
    )

    linked = linked_module_model(_database(), source, package)
    linked_reexport = _linked_symbol(linked, f"{package}.PublicItem")
    assert _link_texts(linked_reexport) == (("Item", f"{models}.html#{models}.Item"),)


def test_recursive_reexport_chains_are_not_followed(tmp_path: Path) -> None:
    root = _package(
        tmp_path,
        init='from .bridge import BridgeItem as PublicItem\n__all__ = ("PublicItem",)\n',
    )
    _write(
        root,
        "bridge.py",
        'from .models import Item as BridgeItem\n__all__ = ("BridgeItem",)\n',
    )
    _write(root, "models.py", '__all__ = ("Item",)\nclass Item:\n    pass\n')
    source = os.fspath(root)
    package = _module_name(root)

    assert one_hop_export_anchor(_database(), source, package, "PublicItem") == ()
    linked = linked_module_model(_database(), source, package)
    assert linked[3] == ()
    assert linked[4] == (
        f"{package}: re-export 'PublicItem' does not resolve to a direct local symbol",
    )


def test_wildcards_external_reexports_and_dynamic_all_produce_sorted_warnings(
    tmp_path: Path,
) -> None:
    root = _package(
        tmp_path,
        init="""from .api import *

__all__ = make_exports()

def visible() -> None:
    pass
""",
    )
    _write(root, "api.py", '__all__ = ("Missing",)\n')
    _write(
        root,
        "external.py",
        'from outside import External\n__all__ = ("External",)\n',
    )
    source = os.fspath(root)
    package = _module_name(root)
    api_module = _module_name(root, "api")
    external_module = _module_name(root, "external")

    warnings = collect_compiler_warnings(_database(), source)

    expected = (
        f"{package}: dynamic __all__; using public-name fallback",
        f"{package}: wildcard import is ignored for API linking",
        f"{api_module}: __all__ name 'Missing' is not a supported local symbol",
        f"{external_module}: __all__ name 'External' is not a supported local symbol",
    )
    assert warnings == tuple(sorted(expected))


def test_body_and_formatting_only_edits_backdate_api_without_changing_payload(
    tmp_path: Path,
) -> None:
    root = _package(tmp_path)
    path = _write(
        root,
        "api.py",
        'def public(value: int) -> int:\n    """Return a value."""\n    return value + 1\n',
    )
    source = os.fspath(root)
    module = _module_name(root, "api")
    db = _database()
    first = module_api(db, source, module)
    db.reset_statistics()

    path.write_text(
        "# implementation changed\n\ndef public(value: int) -> int:\n"
        '    """Return a value."""\n    interim = value * 2\n    return interim\n',
        encoding="utf-8",
    )
    second = module_api(db, source, module)

    assert second == first
    assert db.inspect(module_api, source, module).last_recompute == "backdated"
    statistics = db.statistics()
    assert statistics.query_backdates >= 1
    assert statistics.query_executions >= 1  # decoded source changed


def test_syntax_failure_keeps_the_previous_api_record_and_recovers(tmp_path: Path) -> None:
    root = _package(tmp_path)
    path = _write(root, "api.py", "def public() -> int:\n    return 1\n")
    source = os.fspath(root)
    module = _module_name(root, "api")
    db = _database()

    first = module_api(db, source, module)
    before = db.inspect(module_api, source, module)
    path.write_text("def public(:\n", encoding="utf-8")

    with pytest.raises(CompilationError, match=rf"cannot parse {module} at line 1"):
        module_api(db, source, module)

    retained = db.inspect(module_api, source, module)
    assert retained.changed_at == before.changed_at
    assert retained.last_recompute == before.last_recompute

    path.write_text("def public() -> int:\n    return 2\n", encoding="utf-8")
    recovered = module_api(db, source, module)
    assert recovered == first
    assert db.inspect(module_api, source, module).last_recompute == "backdated"
