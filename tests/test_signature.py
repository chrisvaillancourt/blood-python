"""Reading Blood signatures as `blood show --sig` prints them."""

import pytest

from blood_python.signature import (
    SLICE,
    TUPLE,
    Param,
    Type,
    parse_declaration,
    parse_function,
    parse_manifest,
    parse_struct,
    parse_type,
)


def test_types():
    assert parse_type("u64") == Type("u64")
    assert parse_type("[u8]") == Type(SLICE, (Type("u8"),))
    assert parse_type("std.Vec<std.Option<view str>>") == Type(
        "Vec", (Type("Option", (Type("str"),)),)
    )
    assert parse_type("(u64, diff.Edit)") == Type(TUPLE, (Type("u64"), Type("diff.Edit")))
    assert parse_type("()") == Type(TUPLE, ())


def test_functions():
    fn = parse_function(
        'pub fn f(mut a: [f64], move b: str = ", )", c: Option<u64> = .None) '
        "-> Vec<str> needs { std.sys.Fs } fails { Bad, x.Worse }"
    )
    assert fn.params == (
        Param("a", parse_type("[f64]"), "mut", None),
        Param("b", parse_type("str"), "move", '", )"'),
        Param("c", parse_type("Option<u64>"), "", ".None"),
    )
    assert fn.returns == parse_type("Vec<str>")
    assert fn.needs == ("std.sys.Fs",)
    assert fn.fails == ("Bad", "x.Worse")
    assert parse_function("pub fn g()").returns == Type(TUPLE, ())


def test_contracts_are_skipped():
    fn = parse_function("pub fn q(xs: [f64]) -> f64 requires xs.len >= 1u64 && xs[0] > 0.0")
    assert fn.returns == Type("f64")


def test_generics_are_refused():
    with pytest.raises(ValueError, match="generic"):
        parse_function("pub fn f<T: Ord>(x: T) -> T")


def test_structs():
    fields = parse_struct(
        "namespace n;\n/// Doc.\n@derive(Copy)\npub struct S {\n    /// The {first}.\n"
        "    pub a: u64,\n    priv b: Map<str, u64> = Map.new()\n    pub c: (u8, u8)\n}"
    )
    assert [(f.name, f.public) for f in fields] == [("a", True), ("b", False), ("c", True)]
    assert fields[2].type == parse_type("(u8, u8)")


def test_declarations_ignore_what_comments_and_attributes_say():
    text = (
        "namespace n;\n/// Not an enum. Has no @derive(Show).\n@repr(C, union)\n"
        "@derive(std.Eq, Copy)\npub struct S { pub a: u64 }"
    )
    found = parse_declaration(text)
    assert (found.kind, found.derives) == ("struct", {"Eq", "Copy"})
    service = "/// A struct.\npub shareable service std.sys.Fs default std.sys.SystemFs {\n}"
    assert parse_declaration(service).default == "std.sys.SystemFs"
    assert parse_declaration("pub service Tasks {\n}").default is None


def test_declarations_say_where_they_are():
    found = parse_declaration("namespace a.layer;\npriv layer Live: Fs { fn f() {} }")
    assert (found.kind, found.namespace, found.private) == ("layer", "a.layer", True)
    found = parse_declaration("namespace type;\npub struct S { priv n: u64 }")
    assert (found.kind, found.namespace, found.private) == ("struct", "type", False)


@pytest.mark.parametrize(
    "text",
    [
        'Package { name: "a" }',
        'Package {\n    deps: [Dep { name: "b", x: [1] }]\n    name: "a", // the end }\n}\n// }',
        'Package {\n    name: "a" // }\n    version: "1"\n}',
    ],
)
def test_manifests(text):
    fields, end = parse_manifest(text)
    assert fields["name"] == '"a"'
    again, _ = parse_manifest(f'{text[:end]},\n    extra: "x"{text[end:]}')
    assert again == {**fields, "extra": '"x"'}
