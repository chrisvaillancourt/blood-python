"""Writes the package's `.pyi`, so editors and type checkers know the API."""

from .glue import python_default
from .shim import base
from .signature import Param, Type
from .surface import BYTES, FLOATS, NUMBERS, TEXT, UNIT, Callee, Surface


class Writer:
    def __init__(self, surface: Surface) -> None:
        self.surface = surface

    def result(self, kind: Type) -> str:
        name = kind.name
        if kind == UNIT:
            return "None"
        if name in FLOATS:
            return "float"
        if name in NUMBERS:
            return "int"
        if name == "bool":
            return "bool"
        if kind == TEXT:
            return "str"
        if name == BYTES.name:
            return "bytes"
        if name in ("Vec", "slice"):
            return f"list[{self.result(kind.args[0])}]"
        if name == "Option":
            return f"{self.result(kind.args[0])} | None"
        if name == "tuple":
            return f"tuple[{', '.join(map(self.result, kind.args))}]"
        for group in (self.surface.choices, self.surface.records, self.surface.classes):
            if name in group:
                return group[name].name
        raise AssertionError(f"no stub for {kind}")

    def argument(self, p: Param) -> str:
        kind = base(p)
        if kind.name in ("Vec", "slice"):
            element = kind.args[0]
            buffer = p.mode == "mut"
            text = "_Buffer" if buffer else f"_Sequence[{self.result(element)}]"
            if not buffer and element != TEXT:
                text += " | _Buffer"
        elif kind.name == BYTES.name:
            text = "_Buffer"
        else:
            text = self.result(kind)
        return f"{text} | None" if p.type.name == "Option" else text

    def function(self, c: Callee, name: str, first: list[str], returns: str, pad: str) -> str:
        parts = list(first)
        for p in c.params:
            default = "" if p.default is None else f" = {python_default(p, self.surface)}"
            parts.append(f"{p.name}: {self.argument(p)}{default}")
        head = f"{pad}def {name}({', '.join(parts)}) -> {returns}:"
        return head + (f"\n{doc(c.doc, pad + '    ')}" if c.doc else " ...")


def doc(text: str, pad: str) -> str:
    escaped = text.replace("\\", "\\\\").replace('"""', '\\"\\"\\"')
    lines = escaped.split("\n")
    if len(lines) == 1:
        return f'{pad}"""{escaped}"""'
    return "\n".join(
        [f'{pad}"""{lines[0]}', *(pad + x if x else "" for x in lines[1:]), f'{pad}"""']
    )


def write(surface: Surface) -> str:
    w = Writer(surface)
    out = [
        "# Written by blood-python. Do not edit.",
        "from collections.abc import Buffer as _Buffer, Sequence as _Sequence",
        "from typing import Literal as _Literal, NamedTuple as _NamedTuple, final as _final",
        "",
        f"__all__ = {exported(surface)!r}",
        "",
    ]
    out += aliases(surface)
    out += [
        "",
        "class BloodError(Exception):",
        doc("Any error raised by this package's Blood code.", "    "),
        "",
        "class TrapError(BloodError):",
        doc("A check failed while Blood code ran, such as an index out of range.", "    "),
    ]
    for error in surface.errors.values():
        out += ["", f"class {error.name}(BloodError):"]
        body = [doc(error.doc, "    ")] if error.doc else []
        if error.variants:
            from .surface import snake

            words = ", ".join(repr(snake(v)) for v, _ in error.variants)
            body.append(f"    kind: _Literal[{words}]")
        body += [f"    {f.name}: {w.result(f.type)}" for f in error.fields]
        out += body or ["    ..."]
    for record in surface.records.values():
        out += ["", f"class {record.name}(_NamedTuple):"]
        out += [doc(record.doc, "    ")] if record.doc else []
        out += [f"    {f.name}: {w.result(f.type)}" for f in record.fields]
    for cls in surface.classes.values():
        out += ["", "@_final", f"class {cls.name}:"]
        body = [doc(cls.doc, "    ")] if cls.doc else []
        if cls.new:
            body.append(w.function(cls.new, "__new__", ["cls"], cls.name, "    "))
        for m in cls.methods:
            body.append(w.function(m, m.name, ["self", "/"], w.result(m.returns), "    "))
        for m in cls.statics:
            body.append("    @staticmethod")
            body.append(w.function(m, m.name, [], w.result(m.returns), "    "))
        out += body or ["    ..."]
    for c in surface.functions:
        out += ["", w.function(c, c.name, [], w.result(c.returns), "")]
    return "\n".join(out) + "\n"


def aliases(surface: Surface) -> list[str]:
    return [
        f"type {c.name} = _Literal[{', '.join(map(repr, c.words))}]"
        for c in surface.choices.values()
    ]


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
    return "\n".join(lines)
