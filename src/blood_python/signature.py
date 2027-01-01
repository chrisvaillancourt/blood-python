"""Reads the declarations `blood show` prints."""

import re
from dataclasses import dataclass

TOKEN = re.compile(
    r"""\s*(?://[^\n]*\n\s*)*(
        "(?:\\.|[^"\\])*" | '(?:\\.|[^'\\])*'
      | [A-Za-z_][A-Za-z_0-9#]*(?:\.[A-Za-z_][A-Za-z_0-9#]*)*
      | [0-9][0-9A-Za-z_]*(?:\.[0-9][0-9A-Za-z_]*)?
      | -> | => | && | \|\| | [<>=!]= | \S
    )""",
    re.VERBOSE,
)
OPEN = {"(": ")", "[": "]", "{": "}", "<": ">"}
SLICE, TUPLE, ARRAY = "[]", "()", "[;]"
"""Names for the types that have none. A Blood name can't clash with them."""
CLAUSES = {"needs", "fails", "requires", "ensures"}
KINDS = {"struct", "enum", "service", "layer", "trait", "type", "fn"}


@dataclass(frozen=True)
class Type:
    """A Blood type as written. `SLICE`, `TUPLE` and `ARRAY` name `[T]`, `(A, B)` and `[T; N]`."""

    name: str
    args: tuple["Type", ...] = ()

    def __str__(self) -> str:
        inner = ", ".join(map(str, self.args))
        if self.name == SLICE:
            return f"[{inner}]"
        if self.name == TUPLE:
            return f"({inner})"
        return f"{self.name}<{inner}>" if self.args else self.name


@dataclass(frozen=True)
class Param:
    name: str
    type: Type
    mode: str = ""
    """`mut`, `move`, or empty for a plain borrow."""
    default: str | None = None
    """The default as Blood source."""


@dataclass(frozen=True)
class Function:
    params: tuple[Param, ...]
    returns: Type
    needs: tuple[str, ...]
    fails: tuple[str, ...]


@dataclass(frozen=True)
class Field:
    name: str
    type: Type
    public: bool


class Reader:
    def __init__(self, text: str) -> None:
        self.text = text
        self.tokens = [(m.group(1), m.start(1), m.end(1)) for m in TOKEN.finditer(text)]
        self.at = 0

    def peek(self, ahead: int = 0) -> str:
        index = self.at + ahead
        return self.tokens[index][0] if index < len(self.tokens) else ""

    def next(self) -> str:
        token = self.peek()
        self.at += 1
        return token

    def accept(self, token: str) -> bool:
        if self.peek() == token:
            self.at += 1
            return True
        return False

    def expect(self, token: str) -> None:
        if not self.accept(token):
            raise ValueError(f"expected `{token}` but found `{self.peek()}` in: {self.text}")

    def expression(self, stops: set[str], newline_stops: bool = False) -> str:
        """Source up to a stop token outside brackets."""
        start = end = self.tokens[self.at][1]
        depth = 0
        while self.at < len(self.tokens):
            token, token_start, token_end = self.tokens[self.at]
            if depth == 0 and token in stops:
                break
            if depth == 0 and newline_stops and end > start and "\n" in self.text[end:token_start]:
                break
            if token in "([{":
                depth += 1
            elif token in ")]}":
                depth -= 1
            end = token_end
            self.at += 1
        return self.text[start:end]

    def type(self) -> Type:
        self.accept("view")
        token = self.next()
        if token == "[":
            element = self.type()
            if self.accept(";"):
                return Type(ARRAY, (element, Type(self.expression({"]"})), *self.closed("]")))
            self.expect("]")
            return Type(SLICE, (element,))
        if token == "(":
            return Type(TUPLE, self.list(")"))
        if not re.match(r"[A-Za-z_]", token):
            raise ValueError(f"can't read the type at `{token}` in: {self.text}")
        name = token.removeprefix("std.") if token.count(".") == 1 else token
        return Type(name, self.list(">") if self.accept("<") else ())

    def attribute(self) -> tuple[str, str] | None:
        """An `@name(...)`, if one comes next."""
        if not self.accept("@"):
            return None
        name, inside = self.next(), ""
        if self.accept("("):
            inside = "" if self.peek() == ")" else self.expression({")"})
            self.expect(")")
        return name, inside

    def closed(self, token: str) -> tuple[()]:
        self.expect(token)
        return ()

    def list(self, close: str) -> tuple[Type, ...]:
        items = []
        while not self.accept(close):
            items.append(self.type())
            if not self.accept(","):
                self.expect(close)
                break
        return tuple(items)

    def names(self) -> tuple[str, ...]:
        self.expect("{")
        names = []
        while not self.accept("}"):
            names.append(self.next())
            self.accept(",")
        return tuple(names)


def parse_type(text: str) -> Type:
    return Reader(text).type()


def parse_function(text: str) -> Function:
    reader = Reader(text)
    while reader.next() != "fn":
        if not reader.peek():
            raise ValueError(f"not a function: {text}")
    reader.next()
    if reader.peek() == "<":
        raise ValueError(f"generic functions have no Python form: {text}")
    reader.expect("(")
    params = []
    while not reader.accept(")"):
        mode = reader.next() if reader.peek() in ("mut", "move") else ""
        name = reader.next()
        reader.expect(":")
        kind = reader.type()
        default = reader.expression({",", ")"}) if reader.accept("=") else None
        params.append(Param(name, kind, mode, default))
        reader.accept(",")
    returns = reader.type() if reader.accept("->") else Type(TUPLE)
    needs: tuple[str, ...] = ()
    fails: tuple[str, ...] = ()
    while clause := reader.next():
        if clause == "needs":
            needs = reader.names()
        elif clause == "fails":
            fails = reader.names()
        elif clause in CLAUSES:
            reader.expression(CLAUSES)
    return Function(tuple(params), returns, needs, fails)


@dataclass(frozen=True)
class Declaration:
    kind: str
    """`struct`, `enum`, `service` and so on."""
    derives: frozenset[str]
    default: str | None = None
    """What provides a service when nobody says."""
    private: bool = False
    namespace: str = ""
    """That of its file, which is where the names it uses have their meaning."""


def parse_declaration(text: str) -> Declaration:
    reader = Reader(text)
    derives: set[str] = set()
    private, namespace = False, ""
    while reader.peek():
        if attribute := reader.attribute():
            if attribute[0] == "derive":
                derives |= {d.strip().rpartition(".")[2] for d in attribute[1].split(",")}
            continue
        kind = reader.next()
        if kind == "namespace":
            namespace = reader.next()
        elif kind == "priv":
            private = True
        elif kind in KINDS:
            reader.next()
            default = reader.next() if kind == "service" and reader.accept("default") else None
            return Declaration(kind, frozenset(derives), default, private, namespace)
    raise ValueError(f"not a declaration: {text}")


def parse_manifest(text: str) -> tuple[dict[str, str], int]:
    """The fields of `Package { ... }` as source, and where to insert another one."""
    reader = Reader(text)
    while reader.peek() and not (reader.peek() == "Package" and reader.peek(1) == "{"):
        reader.next()
    reader.expect("Package")
    reader.expect("{")
    end = reader.tokens[reader.at - 1][2]
    fields = {}
    while not reader.accept("}"):
        name = reader.next()
        reader.expect(":")
        fields[name] = reader.expression({",", "}"}, newline_stops=True)
        end = reader.tokens[reader.at - 1][2]
        reader.accept(",")
    return fields, end


def body(text: str, keyword: str) -> tuple[str, Reader]:
    """The text before `keyword`, and a reader placed inside the braces after it."""
    reader = Reader(text)
    while reader.peek() and not (reader.peek() == keyword and reader.peek(2) in ("{", "<")):
        reader.next()
    if reader.peek(2) != "{":
        raise ValueError(f"not a plain {keyword}: {text}")
    head = text[: reader.tokens[reader.at][1]]
    reader.at += 3
    return head, reader


def parse_struct(text: str) -> list[Field]:
    _, reader = body(text, "struct")
    fields = []
    while not reader.accept("}"):
        while reader.attribute():
            pass
        public = False
        while reader.peek() in ("pub", "priv"):
            public = reader.next() == "pub"
        name = reader.next()
        reader.expect(":")
        kind = reader.type()
        if reader.accept("="):
            reader.expression({",", "}"}, newline_stops=True)
        reader.accept(",")
        fields.append(Field(name, kind, public))
    return fields


def parse_enum(text: str) -> list[tuple[str, bool]]:
    """Each variant's name, and whether it carries data."""
    _, reader = body(text, "enum")
    variants = []
    while not reader.accept("}"):
        while reader.attribute():
            pass
        name = reader.next()
        carries = reader.peek() in ("(", "{")
        if carries:
            close = OPEN[reader.next()]
            reader.expression({close})
            reader.expect(close)
        if reader.accept("="):
            reader.expression({",", "}"}, newline_stops=True)
        reader.accept(",")
        variants.append((name, carries))
    return variants
