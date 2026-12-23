"""Writes the package's `.pyi`, so editors and type checkers know the API."""

import ast

from .glue import python_default
from .shim import base
from .signature import SLICE, TUPLE, Param, Type
from .surface import (
    BYTES,
    FLOATS,
    NUMBERS,
    TEXT,
    UNIT,
    Callee,
    Class,
    Error,
    Record,
    Surface,
    snake,
)


class Writer:
    def __init__(self, surface: Surface) -> None:
        self.surface = surface
        self.taken = {name for name in exported(surface)}
        for cls in surface.classes.values():
            self.taken |= {c.name for c in cls.callees()}
        for record in (*surface.records.values(), *surface.errors.values()):
            self.taken |= {f.name for f in record.fields}

    def builtin(self, name: str) -> str:
        """A builtin's name, spelled so that a function called `list` can't hide it."""
        return f"_builtins.{name}" if name in self.taken else name

    def result(self, kind: Type) -> str:
        name = kind.name
        if kind == UNIT:
            return "None"
        if name in FLOATS:
            return self.builtin("float")
        if name in NUMBERS:
            return self.builtin("int")
        if name == BYTES.name:
            return self.builtin("bytes")
        if name == "bool" or kind == TEXT:
            return self.builtin(name)
        if name in ("Vec", SLICE):
            return f"{self.builtin('list')}[{self.result(kind.args[0])}]"
        if name == "Option":
            return f"{self.result(kind.args[0])} | None"
        if name == TUPLE:
            return f"{self.builtin('tuple')}[{', '.join(map(self.result, kind.args))}]"
        for group in (self.surface.choices, self.surface.records, self.surface.classes):
            if name in group:
                return group[name].name
        raise AssertionError(f"no stub for {kind}")

    def argument(self, p: Param) -> str:
        kind = base(p)
        if kind.name == BYTES.name or p.mode == "mut":
            text = "_Buffer"
        elif kind.name in ("Vec", SLICE):
            text = f"_Sequence[{self.result(kind.args[0])}]"
            if kind.args[0] != TEXT:
                text += " | _Buffer"
        else:
            text = self.result(kind)
        return f"{text} | None" if p.type.name == "Option" else text

    def function(self, c: Callee, name: str, first: str, returns: str, pad: str) -> list[str]:
        parts = [first, "/"] if first else []
        for p in c.params:
            default = "" if p.default is None else f" = {python_default(p, self.surface)}"
            parts.append(f"{p.name}: {self.argument(p)}{default}")
        head = f"{pad}def {name}({', '.join(parts)}) -> {returns}:"
        return [head, *docstring(c.doc, pad + "    ")] if c.doc else [f"{head} ..."]

    def error(self, error: Error) -> list[str]:
        body = docstring(error.doc, "    ")
        if error.variants:
            body.append(f"    kind: {literal([snake(v) for v, _ in error.variants])}")
        body += [f"    {f.name}: {self.result(f.type)}" for f in error.fields]
        return ["", f"class {error.name}(BloodError):", *(body or ["    ..."])]

    def record(self, record: Record) -> list[str]:
        """What CPython calls a struct sequence: a tuple whose items also have names."""
        items = ", ".join(self.result(f.type) for f in record.fields) or "()"
        tuple_type = f"{self.builtin('tuple')}[{items}]"
        names = ", ".join(literal([f.name]) for f in record.fields) or "()"
        out = [
            "",
            "@_final",
            f"class {record.name}({tuple_type}):",
            *docstring(record.doc, "    "),
            f"    __match_args__: _ClassVar[{self.builtin('tuple')}[{names}]]",
            f"    def __new__(cls, items: {tuple_type}, /) -> _Self: ...",
        ]
        for f in record.fields:
            out.append(f"    @{self.builtin('property')}")
            # A field may hide one of a tuple's own methods, as it does at run time.
            hides = "  # type: ignore" if f.name in ("count", "index") else ""
            out.append(f"    def {f.name}(self) -> {self.result(f.type)}: ...{hides}")
        return out

    def cls(self, cls: Class) -> list[str]:
        out = ["", "@_final", f"class {cls.name}:", *docstring(cls.doc, "    ")]
        if cls.new:
            # Python passes the class by position, so any name that no parameter has will do.
            first = "cls"
            while first in {p.name for p in cls.new.params}:
                first = f"_{first}"
            out += self.function(cls.new, "__new__", first, cls.name, "    ")
        else:
            out.append("    def __new__(cls, no_constructor: _Never, /) -> _Self: ...")
        for m in cls.methods:
            out += self.function(m, m.name, "self", self.result(m.returns), "    ")
        for m in cls.statics:
            out.append(f"    @{self.builtin('staticmethod')}")
            out += self.function(m, m.name, "", self.result(m.returns), "    ")
        return out


def literal(words: list[str] | tuple[str, ...]) -> str:
    return f"_Literal[{', '.join(map(repr, words))}]"


def docstring(text: str, pad: str) -> list[str]:
    if not text:
        return []
    escaped = text.replace("\\", "\\\\")
    if '"""' in text or text.endswith('"'):
        escaped = escaped.replace('"', '\\"')
    lines = escaped.split("\n")
    if len(lines) == 1:
        return [f'{pad}"""{escaped}"""']
    return [f'{pad}"""{lines[0]}', *(pad + x if x else "" for x in lines[1:]), f'{pad}"""']


def write(surface: Surface) -> str:
    w = Writer(surface)
    out = [
        "# Written by blood-python. Do not edit.",
        "import builtins as _builtins",
        "from collections.abc import Buffer as _Buffer, Sequence as _Sequence",
        "from typing import ClassVar as _ClassVar, Literal as _Literal, Never as _Never, "
        "Self as _Self, final as _final",
        "",
        f"__all__ = {exported(surface)!r}",
        "",
        *aliases(surface),
        "",
        f"class BloodError({w.builtin('Exception')}):",
        *docstring("Any error raised by this package's Blood code.", "    "),
        "",
        "class TrapError(BloodError):",
        *docstring("A check failed while Blood code ran, such as an index out of range.", "    "),
    ]
    for error in surface.errors.values():
        out += w.error(error)
    for record in surface.records.values():
        out += w.record(record)
    for cls in surface.classes.values():
        out += w.cls(cls)
    for c in surface.functions:
        out += ["", *w.function(c, c.name, "", w.result(c.returns), "")]
    return checked("\n".join(out) + "\n")


def checked(source: str) -> str:
    """A type checker drops the whole package over one syntax error, so look for one now."""
    ast.parse(source)
    compile(source, "<generated>", "exec", dont_inherit=True)
    return source


def aliases(surface: Surface) -> list[str]:
    return [f"type {c.name} = {literal(c.words)}" for c in surface.choices.values()]


def compiled(surface: Surface) -> list[str]:
    """What the compiled module holds."""
    groups = (surface.errors, surface.records, surface.classes)
    names = [item.name for group in groups for item in group.values()]
    return ["BloodError", "TrapError", *names, *(c.name for c in surface.functions)]


def exported(surface: Surface) -> list[str]:
    return [*(c.name for c in surface.choices.values()), *compiled(surface)]


def package_init(surface: Surface) -> str:
    lines = ["# Written by blood-python. Do not edit."]
    if surface.choices:
        lines += ["from typing import Literal as _Literal", ""]
    lines += ["from ._native import (", *(f"    {n}," for n in compiled(surface)), ")", ""]
    lines += [*aliases(surface), "", f"__all__ = {exported(surface)!r}", ""]
    return checked("\n".join(lines))
