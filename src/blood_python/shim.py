"""Writes the Blood half of the bridge: one `@export` per function, called from C.

A shim turns C arguments into Blood values, calls the function, then hands the result to C piece by
piece through `BpyOut`. C keeps a stack of Python objects: a leaf pushes one, and `list`, `tuple`
and `record` replace the last few with one that holds them.

Generated names are numbered instead of built from the author's names, so they can't clash.
"""

from .signature import SLICE, TUPLE, Param, Type
from .surface import (
    BYTES,
    FLOATS,
    NUMBERS,
    SIGNED,
    TEXT,
    UNIT,
    UNSIGNED,
    Callee,
    Error,
    Surface,
    snake,
)

SERVICE = """
extern service BpyOut {
    fn open(bpy_cx: u64) = "bpy_open"
    fn none(bpy_cx: u64) = "bpy_none"
    fn boolean(bpy_cx: u64, v: bool) = "bpy_boolean"
    fn int(bpy_cx: u64, v: i64) = "bpy_int"
    fn uint(bpy_cx: u64, v: u64) = "bpy_uint"
    fn float(bpy_cx: u64, v: f64) = "bpy_float"
    fn text(bpy_cx: u64, v: [u8]) = "bpy_text"
    fn bytes(bpy_cx: u64, v: [u8]) = "bpy_bytes"
    fn ints(bpy_cx: u64, v: [i64]) = "bpy_ints"
    fn uints(bpy_cx: u64, v: [u64]) = "bpy_uints"
    fn floats(bpy_cx: u64, v: [f64]) = "bpy_floats"
    fn list(bpy_cx: u64, n: u64) = "bpy_list"
    fn tuple(bpy_cx: u64, n: u64) = "bpy_tuple"
    fn word(bpy_cx: u64, choice: u64, at: u64) = "bpy_word"
    fn record(bpy_cx: u64, kind: u64) = "bpy_record"
    fn object(bpy_cx: u64, class: u64, handle: u64) = "bpy_object"
    fn fail_with(bpy_cx: u64, error: u64) = "bpy_fail"
    fn unusable(bpy_cx: u64, class: u64) = "bpy_unusable"
    fn too_many(bpy_cx: u64, class: u64) = "bpy_too_many"
}

/// CPython hands over valid UTF-8 only, so the fallback is never taken.
priv fn bpy_str(b: [u8]) -> str { std.text.from_utf8_slice(b) ?? "" }

priv fn bpy_buffer(b: [u8]) -> std.bytes.Bytes {
    let out = std.bytes.Bytes.with_capacity(b.len)
    out.push_bytes(b)
    out
}

/// `ends[i]` is where text `i` stops in `all`.
priv fn bpy_strs(all: [u8], ends: [u64]) -> Vec<str> {
    let out: Vec<str> = Vec.with_capacity(ends.len)
    let from: u64 = 0
    for i in 0..ends.len {
        out.push(bpy_str(all[from..ends[i]]))
        from = ends[i]
    }
    out
}
"""


def symbol(callee: Callee) -> str:
    return f"bpy_f{callee.id}"


def is_given(p: Param) -> bool:
    """Whether C says if the argument was passed."""
    return p.default is not None or p.type.name == "Option"


def base(p: Param) -> Type:
    return p.type.args[0] if p.type.name == "Option" else p.type


class Writer:
    def __init__(self, surface: Surface) -> None:
        self.surface = surface
        self.lines: list[str] = []
        self.choices = list(surface.choices)
        self.records = list(surface.records)
        self.errors = list(surface.errors)
        self.classes = list(surface.classes)
        self.temporaries = 0
        self.defaults: dict[str, str] = {}
        """Functions that work out a default, by the file they have to be in."""

    def fresh(self) -> str:
        self.temporaries += 1
        return f"bpy_v{self.temporaries}"

    def put(self, kind: Type, value: str, pad: str) -> list[str]:
        """Statements that push `value`."""
        name = kind.name
        if kind == UNIT:
            return [f"{pad}BpyOut.none(bpy_cx)"]
        if name == "bool":
            return [f"{pad}BpyOut.boolean(bpy_cx, {value})"]
        if name in SIGNED:
            return [f"{pad}BpyOut.int(bpy_cx, {widen(name, value, 'i64')})"]
        if name in UNSIGNED:
            return [f"{pad}BpyOut.uint(bpy_cx, {widen(name, value, 'u64')})"]
        if name in FLOATS:
            return [f"{pad}BpyOut.float(bpy_cx, {widen(name, value, 'f64')})"]
        if kind == TEXT:
            return [f"{pad}BpyOut.text(bpy_cx, {value})"]
        if name == BYTES.name:
            return [f"{pad}BpyOut.bytes(bpy_cx, {value})"]
        if name in ("Vec", SLICE):
            element = kind.args[0]
            bulk = {"i64": "ints", "u64": "uints", "f64": "floats"}.get(element.name)
            if bulk:
                return [f"{pad}BpyOut.{bulk}(bpy_cx, {value})"]
            item = self.fresh()
            return [
                f"{pad}for {item} in {value} {{",
                *self.put(element, item, pad + "    "),
                f"{pad}}}",
                f"{pad}BpyOut.list(bpy_cx, {value}.len{'()' if name == 'Vec' else ''})",
            ]
        if name == "Option":
            item = self.fresh()
            return [
                f"{pad}match {value} {{",
                f"{pad}    .Some({item}) => {{",
                *self.put(kind.args[0], item, pad + "        "),
                f"{pad}    }}",
                f"{pad}    .None => {{",
                f"{pad}        BpyOut.none(bpy_cx)",
                f"{pad}    }}",
                f"{pad}}}",
            ]
        if name == TUPLE:
            out = []
            for i, item in enumerate(kind.args):
                out += self.put(item, f"{value}.{i}", pad)
            return [*out, f"{pad}BpyOut.tuple(bpy_cx, {len(kind.args)})"]
        if name in self.surface.choices:
            at = self.choices.index(name)
            return [f"{pad}BpyOut.word(bpy_cx, {at}, bpy_at{at}({value}))"]
        if name in self.surface.classes:
            return [f"{pad}bpy_new{self.classes.index(name)}(bpy_cx, move {value})"]
        return [f"{pad}bpy_put{self.records.index(name)}(bpy_cx, {value})"]

    def default(self, c: Callee, p: Param, i: int) -> str:
        """A call to a function declared beside `c` and like it, so the text means the same."""
        if p.type.name == "Option":
            return ".None"
        parent = c.path.rpartition(".")[0]
        name = f"bpy_d{c.id}_{i}"
        kind = p.type.args[0] if p.type.name == BYTES.name else p.type
        returns, value = str(kind), p.default
        if kind.name == SLICE:  # A function can't return one: nothing would own its contents.
            returns = f"Vec<{kind.args[0]}>"
            value = f"let bpy_s: {kind} = {value}; bpy_s.to_vec()"
        declared = name if parent == c.namespace else f"{parent}.{name}"
        function = f"pub fn {declared}() -> {returns} {{ {value} }}"
        text = self.defaults.get(c.file, "")
        self.defaults[c.file] = f"{text}\nnamespace {c.namespace}\n{function}\n"
        return f"{parent}.{name}()"

    def argument(self, c: Callee, p: Param, i: int) -> tuple[list[str], list[str], str]:
        """The C-facing parameters, the statements that convert them, and what to pass on."""
        kind = base(p)
        raw, name = f"bpy_p{i}", f"bpy_a{i}"
        if kind.name in NUMBERS or kind.name == "bool":
            params, value = [f"{raw}: {kind.name}"], raw
        elif kind == TEXT:
            params, value = [f"{raw}: [u8]"], f"bpy_str({raw})"
        elif kind.name in self.surface.choices:
            params, value = [f"{raw}: u64"], f"bpy_of{self.choices.index(kind.name)}({raw})"
        elif kind.args[0] == TEXT:
            params = [f"{raw}: [u8]", f"{raw}_ends: [u64]"]
            value = f"bpy_strs({raw}, {raw}_ends)"
        else:
            slices = kind.args[0] if kind.name == BYTES.name else kind
            element = "u8" if kind.name == BYTES.name else kind.args[0]
            params = [f"{'mut ' if p.mode == 'mut' else ''}{raw}: [{element}]"]
            if slices.name == SLICE:
                value = raw
            else:
                value = f"{raw}.to_vec()" if slices.name == "Vec" else f"bpy_buffer({raw})"
        if p.mode == "mut":
            return params, [], f"mut {raw}"
        if not is_given(p):
            lines = [] if value == raw else [f"let {name} = {value}"]
        else:
            params.insert(0, f"{raw}_given: bool")
            some = f".Some({value})" if p.type.name == "Option" else value
            given = f"if {raw}_given {{ {some} }} else {{ {self.default(c, p, i)} }}"
            lines = [f"let {name}: {written(p.type)} = {given}"]
        passed = name if lines else raw
        return params, lines, f"move {passed}" if p.mode == "move" else passed

    def function(self, c: Callee, owner: str | None) -> None:
        params, body, passed = ["bpy_cx: u64"], [], []
        if owner and c.receiver:
            params.append("bpy_handle: u64")
            body += [
                f"let .Some(bpy_self) = std.hot.try_box_take<{owner}>(bpy_handle) else {{",
                f"    BpyOut.unusable(bpy_cx, {self.classes.index(owner)})",
                "    return",
                "}",
                f"defer {{ std.hot.box_put<{owner}>(bpy_handle, move bpy_self) }}",
            ]
            passed.append(("mut " if c.receiver.mode == "mut" else "") + "bpy_self")
        for i, p in enumerate(c.params):
            more, lines, value = self.argument(c, p, i)
            params += more
            body += lines
            passed.append(value)
        call = f"{c.path}({', '.join(passed)})"
        if c.error:
            body += [
                f"let bpy_t = try {call}",
                "BpyOut.open(bpy_cx)",
                "match bpy_t {",
                f"    .Ok({'_' if c.returns == UNIT else 'bpy_r'}) => {{",
                *self.put(c.returns, "bpy_r", "        "),
                "    }",
                "    .Err(bpy_e) => {",
                *self.failure(c.error, "bpy_e", "        "),
                "    }",
                "}",
            ]
        else:
            kept = "" if c.returns == UNIT else "let bpy_r = "
            body += [f"{kept}{call}", "BpyOut.open(bpy_cx)", *self.put(c.returns, "bpy_r", "")]
        # Only an export without `needs` may provide a service, so this one provides `BpyOut` too.
        self.lines += [
            "",
            f"/// {c.path}",
            f'@export("{symbol(c)}")',
            f"pub fn {symbol(c)}({', '.join(params)}) {{",
            f"    provide {{ {', '.join(['BpyOut', *c.layers])} }} {{",
            *(f"        {line}" for line in body),
            "    }",
            "}",
        ]

    def failure(self, error: Error, value: str, pad: str) -> list[str]:
        """Pushes the message and then each attribute."""
        if error.message_field:
            message = f"{value}.{error.message_field}"
        elif error.shows:
            message = f'"${{{value}}}"'
        elif error.variants:
            message = f"bpy_kind{self.errors.index(error.path)}({value})"
        else:
            message = f'"{error.name}"'
        out = [f"{pad}BpyOut.text(bpy_cx, {message})"]
        if error.variants:
            out.append(
                f"{pad}BpyOut.text(bpy_cx, bpy_kind{self.errors.index(error.path)}({value}))"
            )
        for f in error.fields:
            out += self.put(f.type, f"{value}.{f.name}", pad)
        return [*out, f"{pad}BpyOut.fail_with(bpy_cx, {self.errors.index(error.path)})"]

    def types(self) -> None:
        for i, (path, choice) in enumerate(self.surface.choices.items()):
            self.lines += [
                "",
                f"priv fn bpy_at{i}(v: {path}) -> u64 {{",
                "    match v {",
                *(f"        .{v} => {k}" for k, v in enumerate(choice.variants)),
                "    }",
                "}",
                f"priv fn bpy_of{i}(at: u64) -> {path} {{",
                "    match at {",
                *(f"        {k} => .{v}" for k, v in enumerate(choice.variants[:-1])),
                f"        _ => .{choice.variants[-1]}",
                "    }",
                "}",
            ]
        for i, (path, error) in enumerate(self.surface.errors.items()):
            if error.variants:
                self.lines += [
                    "",
                    f"priv fn bpy_kind{i}(e: {path}) -> str {{",
                    "    match e {",
                    *(
                        f'        .{v}{" { .. }" if carries else ""} => "{snake(v)}"'
                        for v, carries in error.variants
                    ),
                    "    }",
                    "}",
                ]
        for i, (path, record) in enumerate(self.surface.records.items()):
            self.lines += [
                "",
                f"priv fn bpy_put{i}(bpy_cx: u64, v: {path}) needs {{ BpyOut }} {{",
                *(line for f in record.fields for line in self.put(f.type, f"v.{f.name}", "    ")),
                f"    BpyOut.record(bpy_cx, {i})",
                "}",
            ]
        for i, path in enumerate(self.classes):
            self.lines += [
                "",
                f"priv fn bpy_new{i}(bpy_cx: u64, move v: {path}) needs {{ BpyOut }} {{",
                f"    match std.hot.try_box_new_shared<{path}>(move v) {{",
                f"        .Ok(handle) => BpyOut.object(bpy_cx, {i}, handle)",
                f"        .Err(_) => BpyOut.too_many(bpy_cx, {i})",
                "    }",
                "}",
                "",
                f'@export("bpy_drop{i}")',
                f"pub fn bpy_drop{i}(handle: u64) {{",
                f"    let _ = std.hot.try_box_drop<{path}>(handle)",
                "}",
            ]


def widen(name: str, value: str, to: str) -> str:
    return value if name == to else f"{value}.to_{to}()"


def written(kind: Type) -> str:
    if kind.name == BYTES.name:
        return str(kind.args[0])
    if kind.name == "Option":
        return f"Option<{written(kind.args[0])}>"
    return str(kind)


def write(surface: Surface) -> tuple[str, dict[str, str]]:
    """A file to compile with the package, and what to add to the end of the package's own."""
    writer = Writer(surface)
    writer.types()
    for c in surface.functions:
        writer.function(c, None)
    for path, cls in surface.classes.items():
        for c in cls.callees():
            writer.function(c, path)
    note = "/// Written by blood-python. Do not edit."
    text = "\n".join([note, f"namespace {surface.namespace}", SERVICE, *writer.lines, ""])
    return text, writer.defaults
