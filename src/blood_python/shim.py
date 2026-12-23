"""Writes the Blood half of the bridge: one `@export` per function, called from C.

A shim turns C arguments into Blood values, calls the function, then hands the result to C piece by
piece through `BpyOut`. C keeps a stack of Python objects: a leaf pushes one, and `list`, `tuple`
and `record` replace the last few with one that holds them.
"""

from .signature import Param, Type
from .surface import BYTES, FLOATS, NUMBERS, SIGNED, TEXT, UNIT, UNSIGNED, Callee, Error, Surface

SERVICE = """
extern service BpyOut {
    fn open(cx: u64) = "bpy_open"
    fn none(cx: u64) = "bpy_none"
    fn boolean(cx: u64, v: bool) = "bpy_boolean"
    fn int(cx: u64, v: i64) = "bpy_int"
    fn uint(cx: u64, v: u64) = "bpy_uint"
    fn float(cx: u64, v: f64) = "bpy_float"
    fn text(cx: u64, v: [u8]) = "bpy_text"
    fn bytes(cx: u64, v: [u8]) = "bpy_bytes"
    fn ints(cx: u64, v: [i64]) = "bpy_ints"
    fn uints(cx: u64, v: [u64]) = "bpy_uints"
    fn floats(cx: u64, v: [f64]) = "bpy_floats"
    fn list(cx: u64, n: u64) = "bpy_list"
    fn tuple(cx: u64, n: u64) = "bpy_tuple"
    fn word(cx: u64, choice: u64, at: u64) = "bpy_word"
    fn record(cx: u64, kind: u64) = "bpy_record"
    fn object(cx: u64, class: u64, handle: u64) = "bpy_object"
    fn fail_with(cx: u64, error: u64) = "bpy_fail"
    fn unusable(cx: u64, class: u64) = "bpy_unusable"
    fn too_many(cx: u64, class: u64) = "bpy_too_many"
}

/// CPython hands over valid UTF-8 only, so the fallback is never taken.
priv fn bpy_str(b: [u8]) -> str { std.text.from_utf8_slice(b) ?? "" }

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
    return "bpy_f_" + callee.path.replace(".", "_")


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

    def fresh(self) -> str:
        self.temporaries += 1
        return f"bpy_v{self.temporaries}"

    def put(self, kind: Type, value: str, pad: str) -> list[str]:
        """Statements that push `value`."""
        name = kind.name
        if kind == UNIT:
            return [f"{pad}BpyOut.none(cx)"]
        if name == "bool":
            return [f"{pad}BpyOut.boolean(cx, {value})"]
        if name in SIGNED:
            return [f"{pad}BpyOut.int(cx, {widen(name, value, 'i64')})"]
        if name in UNSIGNED:
            return [f"{pad}BpyOut.uint(cx, {widen(name, value, 'u64')})"]
        if name in FLOATS:
            return [f"{pad}BpyOut.float(cx, {widen(name, value, 'f64')})"]
        if kind == TEXT:
            return [f"{pad}BpyOut.text(cx, {value})"]
        if name == BYTES.name:
            return [f"{pad}BpyOut.bytes(cx, {value})"]
        if name in ("Vec", "slice"):
            element = kind.args[0]
            bulk = {"i64": "ints", "u64": "uints", "f64": "floats"}.get(element.name)
            if bulk:
                return [f"{pad}BpyOut.{bulk}(cx, {value})"]
            item = self.fresh()
            return [
                f"{pad}for {item} in {value} {{",
                *self.put(element, item, pad + "    "),
                f"{pad}}}",
                f"{pad}BpyOut.list(cx, {value}.len{'()' if name == 'Vec' else ''})",
            ]
        if name == "Option":
            item = self.fresh()
            return [
                f"{pad}match {value} {{",
                f"{pad}    .Some({item}) => {{",
                *self.put(kind.args[0], item, pad + "        "),
                f"{pad}    }}",
                f"{pad}    .None => {{",
                f"{pad}        BpyOut.none(cx)",
                f"{pad}    }}",
                f"{pad}}}",
            ]
        if name == "tuple":
            out = []
            for i, item in enumerate(kind.args):
                out += self.put(item, f"{value}.{i}", pad)
            return [*out, f"{pad}BpyOut.tuple(cx, {len(kind.args)})"]
        if name in self.surface.choices:
            return [
                f"{pad}BpyOut.word(cx, {self.choices.index(name)}, bpy_at_{flat(name)}({value}))"
            ]
        return [f"{pad}bpy_put_{flat(name)}(cx, {value})"]

    def argument(self, p: Param) -> tuple[list[str], list[str], str]:
        """The C-facing parameters, the statements that convert them, and what to pass on."""
        kind = base(p)
        raw = f"bpy_{p.name}"
        name = f"bpy_in_{p.name}"
        owned = p.type.name == "Option"
        if kind.name in NUMBERS or kind.name == "bool":
            params, value = [f"{raw}: {kind.name}"], raw
        elif kind == TEXT:
            params, value = [f"{raw}: [u8]"], f"bpy_str({raw})"
        elif kind.name == BYTES.name:
            params = [f"{raw}: [u8]"]
            value = raw if kind.args[0].name == "slice" else f"{raw}.to_vec()"
        elif kind.name in self.surface.choices:
            params, value = [f"{raw}: u64"], f"bpy_of_{flat(kind.name)}({raw})"
        elif kind.args[0] == TEXT:
            params = [f"{raw}: [u8]", f"{raw}_ends: [u64]"]
            value = f"bpy_strs({raw}, {raw}_ends)"
        else:
            params = [f"{'mut ' if p.mode == 'mut' else ''}{raw}: {Type('slice', kind.args)}"]
            value = raw if kind.name == "slice" else f"{raw}.to_vec()"
        if p.mode == "mut":
            return params, [], f"mut {raw}"
        if not is_given(p):
            lines = [] if value == raw else [f"    let {name} = {value}"]
        else:
            params.insert(0, f"{raw}_given: bool")
            some, other = (f".Some({value})", ".None") if owned else (value, p.default)
            lines = [
                f"    let {name}: {written(p.type)} = if {raw}_given {{ {some} }}"
                f" else {{ {other} }}"
            ]
        passed = name if lines else raw
        return params, lines, f"move {passed}" if p.mode == "move" else passed

    def function(self, c: Callee, owner: str | None) -> None:
        params, body, passed = ["cx: u64"], [], []
        if owner and c.receiver:
            at = self.classes.index(owner)
            params.append("bpy_me: u64")
            body += [
                f"    let .Some(bpy_self) = std.hot.try_box_take<{owner}>(bpy_me) else {{",
                f"        BpyOut.unusable(cx, {at})",
                "        return",
                "    }",
                f"    defer {{ std.hot.box_put<{owner}>(bpy_me, move bpy_self) }}",
            ]
            passed.append(("mut " if c.receiver.mode == "mut" else "") + "bpy_self")
        for p in c.params:
            more, lines, value = self.argument(p)
            params += more
            body += lines
            passed.append(value)
        call = f"{c.path}({', '.join(passed)})"
        layers = []
        if any(n.startswith("std.sys.") for n in c.needs):
            layers.append("std.sys.Host")
        if "std.tasks.Tasks" in c.needs:
            layers.append("std.tasks.PoolTasks")
        kept = "" if c.returns == UNIT else "let bpy_r = "
        inner = []
        if c.error:
            inner += [
                f"let bpy_t = try {call}",
                "BpyOut.open(cx)",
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
            inner += [f"{kept}{call}", "BpyOut.open(cx)", *self.put(c.returns, "bpy_r", "")]
        for layer in layers:
            inner = [f"provide {{ {layer} }} {{", *(f"    {line}" for line in inner), "}"]
        self.lines += [
            "",
            f'@export("{symbol(c)}")',
            f"pub fn {symbol(c)}({', '.join(params)}) needs {{ BpyOut }} {{",
            *body,
            *(f"    {line}" for line in inner),
            "}",
        ]

    def failure(self, error: Error, value: str, pad: str) -> list[str]:
        """Pushes the message and then each attribute."""
        if error.message_field:
            message = f"{value}.{error.message_field}"
        elif error.shows:
            message = f'"${{{value}}}"'
        elif error.variants:
            message = f"bpy_kind_{flat(error.path)}({value})"
        else:
            message = f'"{error.name}"'
        out = [f"{pad}BpyOut.text(cx, {message})"]
        if error.variants:
            out.append(f"{pad}BpyOut.text(cx, bpy_kind_{flat(error.path)}({value}))")
        for f in error.fields:
            out += self.put(f.type, f"{value}.{f.name}", pad)
        return [*out, f"{pad}BpyOut.fail_with(cx, {self.errors.index(error.path)})"]

    def types(self) -> None:
        from .surface import snake

        for path, choice in self.surface.choices.items():
            last = choice.variants[-1]
            self.lines += [
                "",
                f"priv fn bpy_at_{flat(path)}(v: {path}) -> u64 {{",
                "    match v {",
                *(f"        .{v} => {i}" for i, v in enumerate(choice.variants)),
                "    }",
                "}",
                f"priv fn bpy_of_{flat(path)}(at: u64) -> {path} {{",
                "    match at {",
                *(f"        {i} => .{v}" for i, v in enumerate(choice.variants[:-1])),
                f"        _ => .{last}",
                "    }",
                "}",
            ]
        for path, error in self.surface.errors.items():
            if error.variants:
                self.lines += [
                    "",
                    f"priv fn bpy_kind_{flat(path)}(e: {path}) -> str {{",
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
                f"priv fn bpy_put_{flat(path)}(cx: u64, v: {path}) needs {{ BpyOut }} {{",
                *(line for f in record.fields for line in self.put(f.type, f"v.{f.name}", "    ")),
                f"    BpyOut.record(cx, {i})",
                "}",
            ]
        for i, path in enumerate(self.classes):
            self.lines += [
                "",
                f"priv fn bpy_put_{flat(path)}(cx: u64, move v: {path}) needs {{ BpyOut }} {{",
                f"    match std.hot.try_box_new_shared<{path}>(move v) {{",
                f"        .Ok(handle) => BpyOut.object(cx, {i}, handle)",
                f"        .Err(_) => BpyOut.too_many(cx, {i})",
                "    }",
                "}",
                "",
                f'@export("bpy_drop_{flat(path)}")',
                f"pub fn bpy_drop_{flat(path)}(handle: u64) {{",
                f"    let _ = std.hot.try_box_drop<{path}>(handle)",
                "}",
            ]


def flat(path: str) -> str:
    return path.replace(".", "_")


def widen(name: str, value: str, to: str) -> str:
    return value if name == to else f"{value}.to_{to}()"


def written(kind: Type) -> str:
    if kind.name == BYTES.name:
        return str(kind.args[0])
    if kind.name == "Option":
        return f"Option<{written(kind.args[0])}>"
    return str(kind)


def write(surface: Surface) -> str:
    writer = Writer(surface)
    writer.types()
    for c in surface.functions:
        writer.function(c, None)
    for path, cls in surface.classes.items():
        for c in cls.callees():
            writer.function(c, path)
    head = f"/// Written by blood-python. Do not edit.\nnamespace {surface.namespace}\n"
    return head + SERVICE + "\n".join(writer.lines) + "\n"
