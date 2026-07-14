# Acme Widgets Tutorial Package

This regular Python package demonstrates the source shapes documented by
`pyinc-docs`:

- a static tuple-of-strings `__all__`;
- explicit local re-exports;
- same-module and one-hop cross-module annotations;
- a `TYPE_CHECKING` import;
- a recursive regular subpackage;
- a class constructor, property, instance method, class method, and static
  method.

Build it from the repository root:

```console
pyinc-docs build examples/tutorial/acme_widgets \
  --title "Acme Widgets API" \
  --stats
```

The package is source input for the compiler. It is not included in the
`pyinc-docs` wheel.
