"""Works out what a Blood package offers Python, and refuses what has no Python form."""

import keyword
import re
from collections.abc import Callable
from dataclasses import dataclass, field, replace

from .signature import (
    SLICE,
    TUPLE,
    Declaration,
    Field,
    Function,
    Param,
    Type,
    parse_declaration,
    parse_enum,
    parse_function,
    parse_struct,
)

SIGNED = {"i8": 8, "i16": 16, "i32": 32, "i64": 64}
UNSIGNED = {"u8": 8, "u16": 16, "u32": 32, "u64": 64}
FLOATS = {"f32": 32, "f64": 64}
NUMBERS = SIGNED | UNSIGNED | FLOATS
SCALARS = {*NUMBERS, "bool"}
BYTE_BUFFERS = {"bytes.Bytes", "std.bytes.Bytes"}
STRUCT_SEQUENCE = {"n_fields", "n_sequence_fields", "n_unnamed_fields"}
"""What CPython itself stores on the type that records become."""

UNIT = Type(TUPLE)
TEXT = Type("str")
BYTES = Type("[u8]")
"""What `[u8]`, `Vec<u8>` and `std.bytes.Bytes` all become."""


class Unsupported(Exception):
    """A public item that Python can't be given as written."""


@dataclass(frozen=True)
class Scope:
    """Where the names in a declaration have their meaning."""

    namespace: str
    """That of its file."""
    parent: str
    """What its own full name starts with. A declaration can be named into another namespace."""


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
    id: int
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
    namespace: str = ""
    file: str = ""
    """Where it's declared, as is `namespace`. Its defaults have their meaning there."""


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
        self.names = {n: ("exception", "blood-python") for n in ("BloodError", "TrapError")}
        self.open: list[str] = []
        """The records and errors being read, to notice one that contains itself."""
        self.callees = 0

    def fetch(self, names: list[str]) -> None:
        if missing := [n for n in dict.fromkeys(names) if n not in self.known]:
            found = self.show(missing)
            self.known |= {n: found.get(n, {}) for n in missing}

    def scope(self, path: str) -> Scope:
        namespace = parse_declaration(self.known[path]["text"]).namespace
        return Scope(namespace, path.rpartition(".")[0])

    def lookup(self, name: str, scope: Scope) -> tuple[str, dict] | None:
        candidates = spellings(name, scope)
        self.fetch(candidates)
        return next(((c, self.known[c]) for c in candidates if self.known[c]), None)

    def claim(self, name: str, path: str, role: str) -> str:
        """Reserves a public name. One Blood type can't be two things in Python."""
        check_public(name, path)
        other = self.names.setdefault(name, (role, path))
        if other == (role, path):
            return name
        if other[1] == path:
            raise Unsupported(f"`{path}` is used as {other[0]} and as {role}. Use two types")
        raise Unsupported(f"`{path}` can't be `{name}` in Python: `{other[1]}` already uses that")

    def layer(self, need: str, scope: Scope, where: str) -> str:
        """What provides `need`, as the shims have to spell it."""
        if need == "std.tasks.Tasks":
            return "std.tasks.PoolTasks"
        service = self.lookup(need, scope)
        default = parse_declaration(service[1]["text"]).default if service else None
        if not service or not default:
            raise Unsupported(f"{where}: needs `{need}`, which has no default. Provide it inside")
        layer = self.lookup(default, self.scope(service[0]))
        if layer is None:
            raise Unsupported(f"{where}: can't find `{default}`, the default of `{need}`")
        path, item = layer
        if not parse_declaration(item["text"]).private:
            return path
        if self.scope(path).namespace != self.surface.namespace:
            raise Unsupported(
                f"{where}: `{need}` defaults to `{path}`, which is `priv`. Provide it inside, or "
                "make it `pub`"
            )
        # Blood lets the rest of the namespace use a private name, but not in full.
        return path.removeprefix(f"{self.surface.namespace}.")

    def resolve(
        self, kind: Type, scope: Scope, where: str, result: bool, nested: bool = False
    ) -> Type:
        """`kind` with every name spelled in full, once it's known to have a Python form."""

        def inner(t: Type) -> Type:
            return self.resolve(t, scope, where, result, nested=True)

        if kind.name in SCALARS or kind == TEXT or (kind == UNIT and result):
            return kind
        if kind.name in BYTE_BUFFERS:
            return replace(BYTES, args=(Type("std.bytes.Bytes"),))
        if kind.args and kind.name in (SLICE, "Vec"):
            element = kind.args[0]
            if element.name == "u8":
                return replace(BYTES, args=(kind,))
            if not result and element.name not in NUMBERS and element != TEXT:
                raise Unsupported(f"{where}: a list of `{element}` can't be an argument yet")
            return Type(kind.name, (inner(element),))
        if kind.args and kind.name == "Option":
            if kind.args[0].name == "Option" or kind.args[0] == UNIT:
                raise Unsupported(f"{where}: Python can't tell the two `None`s of `{kind}` apart")
            return Type("Option", (inner(kind.args[0]),))
        if kind.name == TUPLE and result:
            return Type(TUPLE, tuple(map(inner, kind.args)))
        if kind.name == TUPLE:
            raise Unsupported(f"{where}: `{kind}` can't be an argument yet")
        if kind.args:
            raise Unsupported(f"{where}: `{kind}` has no Python form yet")
        path = self.named(kind.name, scope, where, result)
        if nested and path in self.surface.classes:
            raise Unsupported(f"{where}: a `{kind}` object can't be inside another value yet")
        return Type(path)

    def named(self, name: str, scope: Scope, where: str, result: bool) -> str:
        found = self.lookup(name, scope)
        if found is None:
            raise Unsupported(f"{where}: can't find the type `{name}`")
        path, item = found
        declaration = parse_declaration(item["text"])
        check_visible(declaration, path, where)
        declared = declaration.kind
        if declared == "enum":
            self.choice(path, item["text"], where)
        elif declared == "struct":
            if not result:
                raise Unsupported(f"{where}: a `{name}` can't be an argument yet")
            if path not in self.surface.classes:
                self.record(path, item["text"], item.get("doc", ""), where)
        else:
            raise Unsupported(f"{where}: `{name}` has no Python form yet")
        return path

    def choice(self, path: str, text: str, where: str) -> None:
        if path not in self.surface.choices:
            variants = parse_enum(text)
            if any(carries for _, carries in variants):
                raise Unsupported(f"{where}: `{path}` has variants that carry data")
            check_words(path, variants)
            name = self.claim(leaf(path), path, "a set of strings")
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
        name = self.claim(leaf(path), path, "a result")
        full = self.fields(path, fields, STRUCT_SEQUENCE)
        self.surface.records[path] = Record(path, name, doc, full)

    def fields(self, path: str, fields: list[Field], reserved: set[str]) -> tuple[Field, ...]:
        """The fields of a record or an error, which become attributes."""
        if path in self.open:
            raise Unsupported(f"`{path}` contains itself, which has no Python form yet")
        self.open.append(path)
        scope = self.scope(path)
        try:
            full = []
            for f in fields:
                where = f"{path}.{f.name}"
                check_name(f.name, where)
                if f.name in reserved or f.name.startswith("__"):
                    raise Unsupported(f"{where}: Python uses `{f.name}` itself here. Rename it")
                kind = self.resolve(f.type, scope, where, True, nested=True)
                full.append(replace(f, type=kind))
            return tuple(full)
        finally:
            self.open.pop()

    def error(self, name: str, scope: Scope, where: str) -> Error:
        found = self.lookup(name, scope)
        if found is None:
            raise Unsupported(f"{where}: can't find the error `{name}`")
        path, item = found
        if path in self.surface.errors:
            return self.surface.errors[path]
        text = item["text"]
        declared = parse_declaration(text)
        check_visible(declared, path, where)
        fields: tuple[Field, ...] = ()
        variants: list[tuple[str, bool]] = []
        python = self.claim(leaf(path), path, "an exception")
        if declared.kind == "enum":
            variants = parse_enum(text)
            check_words(path, variants)
        else:
            public = [f for f in parse_struct(text) if f.public]
            fields = self.fields(path, public, set(dir(Exception)))
        shows = "Show" in declared.derives or self.shows(path)
        error = Error(path, python, item.get("doc", ""), fields, tuple(variants), shows)
        self.surface.errors[path] = error
        return error

    def callee(self, path: str, item: dict, function: Function, owner: str | None) -> Callee:
        scope = self.scope(path)
        params = list(function.params)
        receiver = None
        if owner and params and self.is_type(params[0].type, owner, scope):
            receiver = params.pop(0)
            if receiver.mode == "move":
                raise Unsupported(f"{path}: takes `{leaf(owner)}` by `move`, which would end it")
        full = []
        for p in params:
            where = f"{path}, parameter `{p.name}`"
            check_name(p.name, where)
            if p.mode == "mut" and not (p.type.name == SLICE and p.type.args[0].name in NUMBERS):
                raise Unsupported(f"{where}: `mut` works only for a slice of numbers")
            if p.type.name == "Option" and p.default not in (None, ".None", "Option.None"):
                raise Unsupported(f"{where}: an `Option` can only default to `.None`")
            full.append(replace(p, type=self.resolve(p.type, scope, where, False)))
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
        self.callees += 1
        return Callee(
            id=self.callees,
            path=path,
            name=leaf(path),
            doc=item.get("doc", ""),
            params=tuple(full),
            returns=returns,
            layers=layers,
            error=error,
            receiver=receiver,
            namespace=scope.namespace,
            file=item["file"],
        )

    def is_type(self, kind: Type, path: str, scope: Scope) -> bool:
        if kind.args or leaf(kind.name) != leaf(path):
            return False
        found = self.lookup(kind.name, scope)
        return found is not None and found[0] == path


def spellings(name: str, scope: Scope) -> list[str]:
    """The full names that `name` could mean in `scope`, in the order Blood tries them."""
    if name.startswith("std."):
        return [name]
    near = [f"{place}.{name}" for place in (scope.namespace, scope.parent) if place]
    return [*dict.fromkeys(near), name, f"std.{name}"]


def check_words(path: str, variants: list[tuple[str, bool]]) -> None:
    seen: dict[str, str] = {}
    for variant, _ in variants:
        if not variant.isidentifier():
            raise Unsupported(f"{path}: `{variant}` isn't a Python name. Rename it")
        other = seen.setdefault(snake(variant), variant)
        if other != variant:
            raise Unsupported(
                f"`{path}`: `{other}` and `{variant}` would both be '{snake(variant)}' in Python"
            )


def check_visible(declaration: Declaration, path: str, where: str) -> None:
    if declaration.private:
        raise Unsupported(f"{where}: `{path}` is `priv`. Make it `pub`, since callers see it")


def check_public(name: str, where: str) -> None:
    check_name(name, where)
    if name.startswith("_"):
        raise Unsupported(f"{where}: Python treats names that start with `_` as private")
    if name.startswith(("bpy_", "Bpy")):
        raise Unsupported(f"{where}: names that start with `bpy_` or `Bpy` are for generated code")


def check_name(name: str, where: str) -> None:
    if keyword.iskeyword(name):
        raise Unsupported(f"{where}: `{name}` is a Python keyword. Rename it")
    if not name.isidentifier():
        raise Unsupported(f"{where}: `{name}` isn't a Python name. Rename it")
    if name == "__debug__":
        raise Unsupported(f"{where}: `{name}` isn't a name Python lets you use. Rename it")


def read(namespace: str, listing: list[dict], show: Show, shows: Callable[[str], bool]) -> Surface:
    """`listing` is what `blood map --outline` says about the package's own files."""
    own = [s for s in listing if s["visibility"] == "pub"]
    reader = Reader(namespace, show, shows)
    functions = [s["name"] for s in own if s["kind"] == "fn"]
    structs = {s["name"] for s in own if s["kind"] == "struct"}
    owners = {f.rpartition(".")[0] for f in functions}
    parsed: dict[str, Function] = {}
    problems: list[str] = []

    def attempt(step: Callable[[], None]) -> None:
        try:
            step()
        except (Unsupported, ValueError) as problem:
            if str(problem) not in problems:
                problems.append(str(problem))

    def parse(path: str) -> None:
        if not path.startswith(f"{namespace}."):
            raise Unsupported(f"{path}: is outside the package's namespace, `{namespace}`")
        parsed[path] = parse_function(reader.known[path]["sig"])

    def declare(path: str) -> None:
        name = reader.claim(leaf(path), path, "a class")
        reader.surface.classes[path] = Class(path, name, reader.known[path].get("doc", ""))

    def add(path: str, function: Function) -> None:
        owner = path.rpartition(".")[0]
        cls = reader.surface.classes.get(owner)
        if cls is None:
            reader.claim(leaf(path), path, "a function")
        else:
            check_public(leaf(path), path)
        callee = reader.callee(path, reader.known[path], function, owner if cls else None)
        if cls is None:
            reader.surface.functions.append(callee)
        elif callee.receiver:
            cls.methods.append(callee)
        elif callee.name == "new" and callee.returns == Type(owner):
            cls.new = callee
        else:
            cls.statics.append(callee)

    reader.fetch(functions + sorted(structs & owners))
    for path in functions:
        attempt(lambda path=path: parse(path))
    # One question to Blood about every name the signatures mention, not one for each.
    reader.fetch([n for path, f in parsed.items() for n in mentioned(f, reader.scope(path))])
    for path in sorted(structs & owners):
        attempt(lambda path=path: declare(path))
    for path, function in parsed.items():
        attempt(lambda path=path, function=function: add(path, function))
    if problems:
        raise Unsupported(
            "these public items have no Python form (make them `priv`, or change them):\n"
            + "\n".join(f"  - {p}" for p in problems)
        )
    if not reader.surface.callees():
        raise Unsupported(f"`{namespace}` has no `pub fn` to offer Python")
    return reader.surface


def mentioned(function: Function, scope: Scope) -> list[str]:
    """Every spelling of every type that a signature names."""
    names = {*function.needs, *function.fails}

    def collect(kind: Type) -> None:
        if kind.name not in (*SCALARS, "str", TUPLE, SLICE):
            names.add(kind.name)
        for arg in kind.args:
            collect(arg)

    for kind in (*(p.type for p in function.params), function.returns):
        collect(kind)
    return [s for name in sorted(names) for s in spellings(name, scope)]
