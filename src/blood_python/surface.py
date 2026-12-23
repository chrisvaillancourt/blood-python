"""Works out what a Blood package offers Python, and refuses what has no Python form."""

import keyword
import re
from collections.abc import Callable
from dataclasses import dataclass, field, replace

from .signature import Field, Function, Param, Type, parse_enum, parse_function, parse_struct

SIGNED = {"i8": 8, "i16": 16, "i32": 32, "i64": 64}
UNSIGNED = {"u8": 8, "u16": 16, "u32": 32, "u64": 64}
FLOATS = {"f32": 32, "f64": 64}
NUMBERS = SIGNED | UNSIGNED | FLOATS
SCALARS = {*NUMBERS, "bool"}
BYTE_BUFFERS = {"bytes.Bytes", "std.bytes.Bytes"}
SHOW = re.compile(r"@derive\([^)]*\bShow\b")
DEFAULT_LAYER = re.compile(r"\bservice\s+[\w.]+\s+default\s+([\w.]+)")

UNIT = Type("tuple")
TEXT = Type("str")
BYTES = Type("bytes")
"""What `[u8]`, `Vec<u8>` and `std.bytes.Bytes` all become."""


class Unsupported(Exception):
    """A public item that Python can't be given as written."""


@dataclass(frozen=True)
class Record:
    path: str
    name: str
    doc: str
    fields: tuple[Field, ...]


@dataclass(frozen=True)
class Choice:
    """An enum without data, which Python sees as strings."""

    path: str
    name: str
    variants: tuple[str, ...]

    @property
    def words(self) -> tuple[str, ...]:
        return tuple(snake(v) for v in self.variants)


@dataclass(frozen=True)
class Error:
    path: str
    name: str
    doc: str
    fields: tuple[Field, ...] = ()
    """Public fields, which become attributes."""
    variants: tuple[tuple[str, bool], ...] = ()
    """Of an enum: each becomes a value of the `kind` attribute."""
    shows: bool = False

    @property
    def message_field(self) -> str | None:
        names = {f.name for f in self.fields if f.type == TEXT}
        return next((n for n in ("message", "msg") if n in names), None)


@dataclass(frozen=True)
class Callee:
    path: str
    name: str
    doc: str
    params: tuple[Param, ...]
    returns: Type
    layers: tuple[str, ...]
    """What provides the services it needs."""
    error: Error | None
    receiver: Param | None = None
    """The object a method is called on."""


@dataclass
class Class:
    path: str
    name: str
    doc: str
    new: Callee | None = None
    methods: list[Callee] = field(default_factory=list)
    statics: list[Callee] = field(default_factory=list)

    def callees(self) -> list[Callee]:
        return [*([self.new] if self.new else []), *self.methods, *self.statics]


@dataclass
class Surface:
    namespace: str
    functions: list[Callee] = field(default_factory=list)
    records: dict[str, Record] = field(default_factory=dict)
    choices: dict[str, Choice] = field(default_factory=dict)
    errors: dict[str, Error] = field(default_factory=dict)
    classes: dict[str, Class] = field(default_factory=dict)

    def callees(self) -> list[Callee]:
        out = list(self.functions)
        for cls in self.classes.values():
            out += cls.callees()
        return out


def snake(name: str) -> str:
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", "_", name).lower()


def leaf(path: str) -> str:
    return path.rpartition(".")[2]


Show = Callable[[list[str]], dict[str, dict]]
"""Looks definitions up by full name; names that don't exist are left out."""


class Reader:
    def __init__(self, namespace: str, show: Show, shows: Callable[[str], bool]) -> None:
        self.show = show
        self.shows = shows
        self.surface = Surface(namespace)
        self.known: dict[str, dict] = {}
        self.names = {name: "blood-python" for name in ("BloodError", "TrapError")}

    def lookup(self, name: str, scope: str) -> tuple[str, dict] | None:
        candidates = [f"{scope}.{name}", name, f"std.{name}"]
        missing = [c for c in candidates if c not in self.known]
        if missing:
            found = self.show(missing)
            self.known |= {c: found.get(c, {}) for c in missing}
        return next(((c, self.known[c]) for c in candidates if self.known[c]), None)

    def claim(self, name: str, path: str) -> str:
        check_name(name, path)
        other = self.names.setdefault(name, path)
        if other != path:
            raise Unsupported(f"`{path}` can't be `{name}` in Python: {other} already uses that")
        return name

    def layer(self, need: str, scope: str, where: str) -> str:
        if need == "std.tasks.Tasks":
            return "std.tasks.PoolTasks"
        found = self.lookup(need, scope)
        default = DEFAULT_LAYER.search(found[1]["text"]) if found else None
        if not default:
            raise Unsupported(f"{where}: needs `{need}`, which has no default. Provide it inside")
        return default.group(1)

    def resolve(
        self, kind: Type, scope: str, where: str, result: bool, nested: bool = False
    ) -> Type:
        """`kind` with every name spelled in full, once it's known to have a Python form."""

        def inner(t: Type) -> Type:
            return self.resolve(t, scope, where, result, nested=True)

        if kind.name in SCALARS or kind in (TEXT, UNIT):
            return kind
        if kind.name in BYTE_BUFFERS and result:
            return replace(BYTES, args=(Type("std.bytes.Bytes"),))
        if kind.name in ("slice", "Vec"):
            element = kind.args[0]
            if element.name == "u8":
                return replace(BYTES, args=(kind,))
            if not result and element.name not in NUMBERS and element != TEXT:
                raise Unsupported(f"{where}: a list of `{element}` can't be an argument yet")
            return Type(kind.name, (inner(element),))
        if kind.name == "Option":
            if not result and kind.args[0].name == "Option":
                raise Unsupported(f"{where}: Python can't tell the two `None`s of `{kind}` apart")
            return Type("Option", (inner(kind.args[0]),))
        if kind.name == "tuple" and result:
            return Type("tuple", tuple(map(inner, kind.args)))
        if kind.args or kind.name == "tuple":
            raise Unsupported(f"{where}: `{kind}` has no Python form yet")
        path = self.named(kind.name, scope, where, result)
        if nested and path in self.surface.classes:
            raise Unsupported(f"{where}: a `{kind}` object can't be inside another value yet")
        return Type(path)

    def named(self, name: str, scope: str, where: str, result: bool) -> str:
        found = self.lookup(name, scope)
        if found is None:
            raise Unsupported(f"{where}: can't find the type `{name}`")
        path, item = found
        text = item["text"]
        if re.search(r"\benum\s", text):
            self.choice(path, text, where)
        elif re.search(r"\bstruct\s", text):
            if not result:
                raise Unsupported(f"{where}: a `{name}` can't be an argument yet")
            if path not in self.surface.classes:
                self.record(path, text, item.get("doc", ""), where)
        else:
            raise Unsupported(f"{where}: `{name}` has no Python form yet")
        return path

    def choice(self, path: str, text: str, where: str) -> None:
        if path in self.surface.choices:
            return
        variants = parse_enum(text)
        if any(carries for _, carries in variants):
            raise Unsupported(f"{where}: `{path}` has variants that carry data")
        name = self.claim(leaf(path), path)
        self.surface.choices[path] = Choice(path, name, tuple(v for v, _ in variants))

    def record(self, path: str, text: str, doc: str, where: str) -> None:
        if path in self.surface.records:
            return
        fields = parse_struct(text)
        if private := next((f.name for f in fields if not f.public), None):
            raise Unsupported(
                f"{where}: `{path}` has the private field `{private}`. Return a struct whose "
                f"fields are all `pub`, or declare it in this package to make it a class"
            )
        scope = path.rpartition(".")[0]
        full = tuple(self.field(f, scope, path) for f in fields)
        self.surface.records[path] = Record(path, self.claim(leaf(path), path), doc, full)

    def field(self, f: Field, scope: str, path: str) -> Field:
        where = f"{path}.{f.name}"
        check_name(f.name, where)
        return replace(f, type=self.resolve(f.type, scope, where, True, nested=True))

    def error(self, name: str, scope: str, where: str) -> Error:
        found = self.lookup(name, scope)
        if found is None:
            raise Unsupported(f"{where}: can't find the error `{name}`")
        path, item = found
        if path in self.surface.errors:
            return self.surface.errors[path]
        text = item["text"]
        fields: list[Field] = []
        variants: list[tuple[str, bool]] = []
        if re.search(r"\benum\s", text):
            variants = parse_enum(text)
        else:
            inside = path.rpartition(".")[0]
            for f in parse_struct(text):
                if f.public:
                    fields.append(self.field(f, inside, path))
        shows = bool(SHOW.search(text)) or self.shows(path)
        python = self.claim(leaf(path), path)
        error = Error(path, python, item.get("doc", ""), tuple(fields), tuple(variants), shows)
        self.surface.errors[path] = error
        return error

    def callee(self, path: str, item: dict, function: Function, owner: str | None) -> Callee:
        scope = self.surface.namespace
        params = list(function.params)
        receiver = None
        if owner and params and params[0].type == Type(leaf(owner)):
            receiver = params.pop(0)
            if receiver.mode == "move":
                raise Unsupported(f"{path}: takes `{leaf(owner)}` by `move`, which would end it")
        full = []
        for p in params:
            where = f"{path}, parameter `{p.name}`"
            check_name(p.name, where)
            kind = self.resolve(p.type, scope, where, False)
            if p.mode == "mut" and not (p.type.name == "slice" and p.type.args[0].name in NUMBERS):
                raise Unsupported(f"{where}: `mut` works only for a slice of numbers")
            if p.type.name == "Option" and p.default not in (None, ".None", "Option.None"):
                raise Unsupported(f"{where}: an `Option` can only default to `.None`")
            full.append(replace(p, type=kind))
        optional = False
        for p in full:
            if optional and p.default is None:
                raise Unsupported(f"{path}: `{p.name}` needs a default, like those before it")
            optional = p.default is not None
        if len(function.fails) > 1:
            raise Unsupported(
                f"{path}: fails with {len(function.fails)} types; gather them in one enum"
            )
        error = self.error(function.fails[0], scope, path) if function.fails else None
        layers = tuple(self.layer(need, scope, path) for need in function.needs)
        returns = self.resolve(function.returns, scope, f"{path}, result", True)
        name = leaf(path)
        doc = item.get("doc", "")
        return Callee(path, name, doc, tuple(full), returns, layers, error, receiver)


def check_name(name: str, where: str) -> None:
    if keyword.iskeyword(name):
        raise Unsupported(f"{where}: `{name}` is a Python keyword. Rename it")
    if not name.isidentifier():
        raise Unsupported(f"{where}: `{name}` isn't a Python name. Rename it")


def read(namespace: str, listing: list[dict], show: Show, shows: Callable[[str], bool]) -> Surface:
    """`listing` is what `blood map --sig` says about the package."""
    own = [
        s
        for s in listing
        if s["visibility"] == "pub"
        and s["name"].startswith(f"{namespace}.")
        and not leaf(s["name"]).startswith(("bpy_", "Bpy"))
    ]
    reader = Reader(namespace, show, shows)
    functions = [s["name"] for s in own if s["kind"] == "fn"]
    structs = [s["name"] for s in own if s["kind"] == "struct"]
    items = show(functions + structs)
    reader.known |= items
    problems: list[str] = []

    owners = {f.rpartition(".")[0] for f in functions}
    for path in structs:
        if path in owners:
            name = reader.claim(leaf(path), path)
            reader.surface.classes[path] = Class(path, name, items[path].get("doc", ""))

    for path in functions:
        item = items[path]
        owner = path.rpartition(".")[0]
        cls = reader.surface.classes.get(owner)
        try:
            function = parse_function(item["sig"])
            callee = reader.callee(path, item, function, owner if cls else None)
            if cls is None:
                reader.claim(callee.name, path)
                reader.surface.functions.append(callee)
            elif callee.receiver:
                cls.methods.append(callee)
            elif callee.name == "new" and callee.returns == Type(owner):
                cls.new = callee
            else:
                cls.statics.append(callee)
        except (Unsupported, ValueError) as problem:
            problems.append(str(problem))
    if problems:
        raise Unsupported(
            "these public items have no Python form (make them `priv`, or change them):\n"
            + "\n".join(f"  - {p}" for p in problems)
        )
    if not reader.surface.callees():
        raise Unsupported(f"`{namespace}` has no `pub fn` to offer Python")
    return reader.surface
