"""Writes the C half that's particular to one package: tables, and a wrapper per function."""

import ast
import re

from .shim import base, is_given, symbol
from .signature import SLICE, Param, Type
from .surface import (
    BYTES,
    FLOATS,
    NUMBERS,
    SIGNED,
    TEXT,
    UNSIGNED,
    Callee,
    Class,
    Error,
    Surface,
    snake,
)

STEMS = {
    **{name: f"int{bits}" for name, bits in SIGNED.items()},
    **{name: f"uint{bits}" for name, bits in UNSIGNED.items()},
    "f32": "float",
    "f64": "double",
}
CODES = {"i": "bhilqn", "u": "BHILQN", "f": "fd"}


def quote(text: str) -> str:
    out = []
    for byte in text.encode():
        char = chr(byte)
        if char == "\n":
            out.append("\\n")
        elif char in '"\\?':
            out.append("\\" + char)
        elif 32 <= byte < 127:
            out.append(char)
        else:
            out.append(f"\\{byte:03o}")
    return '"' + "".join(out) + '"'


def strings(items: list[str] | tuple[str, ...]) -> str:
    return "{" + ", ".join([*map(quote, items), "NULL"]) + "}"


def c_type(name: str) -> str:
    return STEMS[name] if name[0] == "f" else f"{STEMS[name]}_t"


def python_default(p: Param, surface: Surface) -> str:
    """The default as Python source, or `...` when Blood would have to work it out."""
    text = p.default or ""
    if p.type.name == "Option":
        return "None"
    if p.type.name in surface.choices:
        variant = text.rpartition(".")[2]
        known = variant in surface.choices[p.type.name].variants
        return repr(snake(variant)) if known else "..."
    if p.type.name == "bool" and text in ("true", "false"):
        return text.capitalize()
    if p.type.name in NUMBERS:
        suffixes = "f" if p.type.name in FLOATS else "[ui]"
        text = re.sub(rf"_?{suffixes}(8|16|32|64)$", "", text)
    elif p.type != TEXT or not re.fullmatch(r'"[^"\\$]*"', text):
        return "..."
    try:
        return ascii(ast.literal_eval(text))
    except (ValueError, SyntaxError):
        return "..."


def text_signature(c: Callee, surface: Surface, first: str = "") -> str:
    parts = [first] if first else []
    for p in c.params:
        optional = p.default is not None
        parts.append(f"{p.name}={python_default(p, surface)}" if optional else p.name)
    return f"({', '.join(parts)})"


def argument(p: Param, i: int, surface: Surface) -> tuple[str, str, list[str]]:
    """How to read argument `i`: its variable, the C call that fills it, and what to pass on."""
    kind = base(p)
    if kind.name in NUMBERS:
        read = f"bpy_store_{STEMS[kind.name]}(&s, {i}, v[{i}], &a{i})"
        return f"{c_type(kind.name)} a{i} = 0", read, [f"a{i}"]
    if kind.name == "bool":
        return f"bool a{i} = false", f"bpy_as_bool(&s, {i}, v[{i}], &a{i})", [f"a{i}"]
    if kind.name in surface.choices:
        at = list(surface.choices).index(kind.name)
        read = f"bpy_as_choice(&s, {i}, v[{i}], &bpy_choices[{at}], &a{i})"
        return f"uint64_t a{i} = 0", read, [f"a{i}"]
    variable = f"bpy_slice a{i} = {{0}}"
    passed = [f"a{i}.data", f"a{i}.count"]
    if kind == TEXT:
        return variable, f"bpy_as_text(&s, {i}, v[{i}], &a{i})", passed
    if kind.name == BYTES.name and p.mode != "mut":
        return variable, f"bpy_as_bytes(&s, {i}, v[{i}], &a{i})", passed
    element = Type("u8") if kind.name == BYTES.name else kind.args[0]
    if element == TEXT:
        read = f"bpy_as_texts(&s, {i}, v[{i}], &a{i})"
        return variable, read, [*passed, f"a{i}.ends", f"a{i}.texts"]
    codes, size = CODES[element.name[0]], NUMBERS[element.name] // 8
    if p.mode == "mut":
        codes = "Bbc" if element.name == "u8" else codes
        want = quote(f"a writable buffer of {element}")
        read = f'bpy_as_writable(&s, {i}, v[{i}], {want}, "{codes}", {size}, &a{i})'
        return variable, read, [f"(void *)a{i}.data", f"a{i}.count"]
    want = quote(f"a sequence or buffer of {element}")
    store = f"bpy_store_{STEMS[element.name]}"
    read = f'bpy_as_numbers(&s, {i}, v[{i}], {want}, "{codes}", {size}, {store}, &a{i})'
    return variable, read, passed


def is_buffer(p: Param) -> bool:
    """Whether Blood may read the argument where Python keeps it."""
    kind = base(p)
    return kind.name == BYTES.name or (kind.name in (SLICE, "Vec") and kind.args[0] != TEXT)


def wrapper(c: Callee, surface: Surface, cls: Class | None) -> str:
    name = symbol(c)
    constructs = cls is not None and c is cls.new
    variables, reads, passed, releases = [], [], [], []
    for i, p in enumerate(c.params):
        variable, read, values = argument(p, i, surface)
        variables.append(f"    {variable};")
        if variable.startswith("bpy_slice"):
            releases.append(f"    bpy_release(&a{i});")
        if is_given(p):
            given = f"v[{i}]" + (f" && v[{i}] != Py_None" if p.type.name == "Option" else "")
            variables.append(f"    bool g{i} = {given};")
            read = f"g{i} && {read}"
            passed.append(f"g{i}")
        passed += values
        reads.append(f"    if ({read}) goto done;")
    buffers = [i for i, p in enumerate(c.params) if is_buffer(p)]
    for i in (i for i in buffers if c.params[i].mode == "mut"):
        for k in (k for k in buffers if k != i and (k > i or c.params[k].mode != "mut")):
            reads.append(f"    if (bpy_apart(&s, {i}, &a{i}, {k}, &a{k})) goto done;")
    if constructs:
        head = f"static PyObject *py_{name}(PyTypeObject *type, PyObject *args, PyObject *kwargs)"
        sort, unused = "bpy_sort_new(&s, args, kwargs, v)", "type"
    else:
        head = (
            f"static PyObject *py_{name}(PyObject *self, PyObject *const *args, "
            "Py_ssize_t given, PyObject *kwnames)"
        )
        sort, unused = "bpy_sort(&s, args, given, kwnames, v)", "self"
    call = ["(uint64_t)(uintptr_t)&call"]
    if c.receiver:
        call.append("((bpy_instance *)self)->handle")
    shown = cls.name if constructs else c.name
    required = sum(p.default is None for p in c.params)
    names = ", ".join(quote(p.name) for p in c.params) or "NULL"
    return "\n".join(
        [
            head + " {",
            f"    (void){unused};",
            f"    static const char *const names[] = {{{names}}};",
            f"    static const bpy_signature s = "
            f"{{{quote(shown)}, names, {len(c.params)}, {required}}};",
            f"    PyObject *v[{max(len(c.params), 1)}] = {{NULL}}, *out = NULL;",
            f"    if ({sort}) return NULL;",
            *variables,
            *reads,
            "    bpy_call call;",
            f"    bpy_start(&call, {'self' if c.receiver else 'NULL'});",
            f"    {name}({', '.join([*call, *passed])});",
            "    out = bpy_finish(&call);",
            *(["done:"] if reads else []),
            *releases,
            "    return out;",
            "}",
            "",
        ]
    )


def method_table(callees: list[Callee], surface: Surface, cls: Class | None) -> list[str]:
    rows = []
    for c in callees:
        static = " | METH_STATIC" if cls and not c.receiver else ""
        signature = text_signature(c, surface, "$self, /" if c.receiver else "")
        rows += [
            f"    {{{quote(c.name)}, (PyCFunction)(void (*)(void))py_{symbol(c)},",
            f"     METH_FASTCALL | METH_KEYWORDS{static},",
            f"     {quote(f'{c.name}{signature}\n--\n\n{c.doc}')}}},",
        ]
    return [*rows, "    {NULL, NULL, 0, NULL},"]


def attributes(error: Error) -> list[str]:
    return [*(["kind"] if error.variants else []), *(f.name for f in error.fields)]


def tables(surface: Surface, module: str) -> list[str]:
    out, choices, records, errors, classes = [], [], [], [], []
    for i, choice in enumerate(surface.choices.values()):
        out.append(f"static const char *const words_{i}[] = {strings(choice.words)};")
        choices.append(f"    {{{quote(choice.name)}, words_{i}, {len(choice.words)}}},")
    for i, r in enumerate(surface.records.values()):
        fields = "".join(f"{{{quote(f.name)}, NULL}}, " for f in r.fields)
        out.append(f"static PyStructSequence_Field fields_{i}[] = {{{fields}{{NULL, NULL}}}};")
        name = quote(f"{module}.{r.name}")
        records.append(f"    {{{{{name}, {quote(r.doc)}, fields_{i}, {len(r.fields)}}}, NULL}},")
    for i, e in enumerate(surface.errors.values()):
        names = attributes(e)
        out.append(f"static const char *const attributes_{i}[] = {strings(names)};")
        name = quote(f"{module}.{e.name}")
        errors.append(f"    {{{name}, {quote(e.doc)}, attributes_{i}, {len(names)}, NULL}},")
    for i, cls in enumerate(surface.classes.values()):
        out.append(f"static PyType_Spec spec_{i};")
        classes.append(f"    {{{quote(cls.name)}, &spec_{i}, bpy_drop{i}, NULL}},")
    return [
        *out,
        "static bpy_choice bpy_choices[] = {",
        *choices,
        "    {NULL, NULL, 0},",
        "};",
        "static bpy_record_kind bpy_records[] = {",
        *records,
        "    {{NULL, NULL, NULL, 0}, NULL},",
        "};",
        "static bpy_error_kind bpy_errors[] = {",
        *errors,
        "    {NULL, NULL, NULL, 0, NULL},",
        "};",
        "static bpy_class_kind bpy_classes[] = {",
        *classes,
        "    {NULL, NULL, NULL, NULL},",
        "};",
    ]


def class_type(at: int, cls: Class, surface: Surface, module: str) -> list[str]:
    slots = ["Py_tp_dealloc, (void *)bpy_dealloc", f"Py_tp_methods, methods_{at}"]
    flags = "Py_TPFLAGS_DEFAULT | Py_TPFLAGS_IMMUTABLETYPE"
    doc = cls.doc
    if cls.new:
        about = "\n\n".join(d for d in (cls.doc, cls.new.doc) if d)
        doc = f"{cls.name}{text_signature(cls.new, surface)}\n--\n\n{about}"
        slots.append(f"Py_tp_new, (void *)py_{symbol(cls.new)}")
    else:
        flags += " | Py_TPFLAGS_DISALLOW_INSTANTIATION"
    slots.append(f"Py_tp_doc, (void *){quote(doc)}")
    return [
        f"static PyMethodDef methods_{at}[] = {{",
        *method_table([*cls.methods, *cls.statics], surface, cls),
        "};",
        f"static PyType_Slot slots_{at}[] = {{",
        *(f"    {{{slot}}}," for slot in slots),
        "    {0, NULL},",
        "};",
        f"static PyType_Spec spec_{at} = {{{quote(f'{module}.{cls.name}')}, "
        f"sizeof(bpy_instance), 0, {flags}, slots_{at}}};",
        "",
    ]


def write(surface: Surface, module: str, header: str) -> str:
    out = [
        "/* Written by blood-python. Do not edit. */",
        "#define PY_SSIZE_T_CLEAN",
        "#include <Python.h>",
        f'#include "{header}"',
        '#include "runtime.h"',
        "",
        *tables(surface, module),
        "",
        '#include "runtime.c"',
        "",
    ]
    out += [wrapper(c, surface, None) for c in surface.functions]
    for at, cls in enumerate(surface.classes.values()):
        out += [wrapper(c, surface, cls) for c in cls.callees()]
        out += class_type(at, cls, surface, module)
    return "\n".join(
        [
            *out,
            "static PyMethodDef methods[] = {",
            *method_table(surface.functions, surface, None),
            "};",
            "",
            "static int fill(PyObject *m) {",
            f"    return bpy_fill(m, {quote(f'{module}.BloodError')}, "
            f"{quote(f'{module}.TrapError')});",
            "}",
            "",
            "static PyModuleDef_Slot slots[] = {",
            "    {Py_mod_exec, (void *)fill},",
            "    {Py_mod_multiple_interpreters, Py_MOD_MULTIPLE_INTERPRETERS_NOT_SUPPORTED},",
            "#ifdef Py_GIL_DISABLED",
            "    {Py_mod_gil, Py_MOD_GIL_NOT_USED},",
            "#endif",
            "    {0, NULL},",
            "};",
            "static struct PyModuleDef definition = {",
            f"    PyModuleDef_HEAD_INIT, {quote(f'{module}._native')}, NULL, 0, methods, slots,",
            "    NULL, NULL, NULL};",
            "PyMODINIT_FUNC PyInit__native(void) { return PyModuleDef_Init(&definition); }",
            "",
        ]
    )
